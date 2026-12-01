package dev.mcaibuilder.bridge.sim;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import dev.mcaibuilder.bridge.contracts.BuildPhase;
import dev.mcaibuilder.bridge.contracts.PlanContract;
import dev.mcaibuilder.bridge.contracts.StepContract;

import java.util.ArrayList;
import java.util.Comparator;
import java.util.EnumMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * Pure CPU in-memory construction simulator executing clearance, 4-phase reach-cluster (or legacy Y-layer)
 * placement, 3D voxel A* pathfinding (up to 512 steps), line-of-sight support-face raycasting, Shift sneak
 * anti-swallow checks, supply-chest material &amp; scaffold-dirt transfers, temporary scaffolds inside unplaced
 * {@code designCells} air columns (with auto-reclaim), and {@code defer_on_shortage} furnishing deferral/resume.
 */
public final class CpuConstructionSimulator {
    private static final int BATCH_FETCH_LIMIT = 1024;
    private static final int SCAFFOLD_FETCH_BATCH = 64;
    private static final int DESCENT_DIRT_RESERVE = 4;
    private static final int CLUSTER_LOOKAHEAD = 64;
    private static final int SAFE_LEDGE_DROP = 6;

    public enum ScheduleMode {
        FOUR_PHASE_CLUSTER,
        LEGACY_Y_LAYER
    }

    public record SimulationMetrics(
            String status,
            String pauseReason,
            String blockedTarget,
            int totalTargets,
            int placedBlocks,
            int clearedBlocks,
            int autoMergedVegetation,
            int deferredShortageCount,
            int llmRescueTurns,
            int furnitureSwallowedEvents,
            int sneakPlacements,
            int scaffoldsPlaced,
            int scaffoldsReclaimed,
            int activeScaffoldsRemaining,
            int supplyTrips,
            double totalTravelDistance,
            long elapsedMillis,
            Map<BuildPhase, Integer> placedByPhase,
            boolean worldVerified
    ) {}

    public record HotSwapSummary(
            int totalTargets,
            int inheritedKeepCount,
            int remainingAddCount,
            int replaceCount,
            int removeCount,
            int activeScaffoldsInherited
    ) {}

    public record CursorState(
            int processed,
            int totalSteps,
            int placedBlocks,
            int clearedBlocks,
            int deferredShortageCount,
            BuildPhase currentPhase,
            String currentClusterId,
            SimPos npcFeet
    ) {}

    public Set<SimPos> activeScaffoldPositions() {
        return Set.copyOf(activeScaffolds);
    }

    public int duplicatePlacements() {
        return duplicatePlacements;
    }

    private final InMemoryVoxelWorld world;
    private final Set<SimPos> designCells = new HashSet<>();
    private final Map<SimPos, SimBlockState> expectedByWorld = new LinkedHashMap<>();
    private final List<PhaseClusterScheduler.ScheduledTarget> activeQueue = new ArrayList<>();
    private final List<PhaseClusterScheduler.ScheduledTarget> deferredShortageQueue = new ArrayList<>();
    private final Set<SimPos> deferredShortageSet = new HashSet<>();
    private final Map<String, Integer> carried = new LinkedHashMap<>();
    private final Set<SimPos> activeScaffolds = new HashSet<>();
    private final List<SimPos> clearanceOrder = new ArrayList<>();
    private final Map<BuildPhase, Integer> placedByPhase = new EnumMap<>(BuildPhase.class);
    private final SimPos[] chamberQueue = new SimPos[96];
    private final int[] chamberParent = new int[96];
    private final Set<Long> chamberVisited = new HashSet<>(128);
    private final Set<Long> cachedEscapeAirCells = new HashSet<>(256);
    private SimPos cachedSafeFeet = null;
    private int cachedSafeDirt = -1;
    private int cachedScaffoldsReclaimed = -1;

    private SimPos npcFeet;
    private int cursor = 0;
    private int clearanceCursor = 0;
    private int placedBlocks = 0;
    private int clearedBlocks = 0;
    private int initialClearanceCount = 0;
    private int duplicatePlacements = 0;
    private int autoMergedCount = 0;
    private int llmRescueTurns = 0;
    private int furnitureSwallowedEvents = 0;
    private int sneakPlacements = 0;
    private int scaffoldsPlaced = 0;
    private int scaffoldsReclaimed = 0;
    private int supplyTrips = 0;
    private double travelDistance = 0.0;
    private String status = "READY";
    private String pauseReason = null;
    private String blockedTarget = null;
    private boolean cleaningScaffolds = false;
    private final boolean survivalSupply;
    private final SimPos planOrigin;
    private final int planRotation;

    public CpuConstructionSimulator(InMemoryVoxelWorld world,
                                    List<PhaseClusterScheduler.ScheduledTarget> scheduledTargets,
                                    Set<SimPos> explicitExcavation,
                                    boolean survivalSupply) {
        this(world, scheduledTargets, explicitExcavation, survivalSupply, world.origin(), 0);
    }

    public CpuConstructionSimulator(InMemoryVoxelWorld world,
                                    List<PhaseClusterScheduler.ScheduledTarget> scheduledTargets,
                                    Set<SimPos> explicitExcavation,
                                    boolean survivalSupply,
                                    SimPos planOrigin,
                                    int planRotation) {
        this.world = world;
        this.survivalSupply = survivalSupply;
        this.planOrigin = planOrigin;
        this.planRotation = planRotation;
        this.npcFeet = world.spawn();
        for (BuildPhase p : BuildPhase.values()) {
            placedByPhase.put(p, 0);
        }
        for (PhaseClusterScheduler.ScheduledTarget t : scheduledTargets) {
            designCells.add(t.world());
            expectedByWorld.put(t.world(), t.state());
            activeQueue.add(t);
        }

        SimPhysics.ClearancePlan clearance = SimPhysics.planClearance(world, expectedByWorld, explicitExcavation);
        if (!clearance.obstacles().isEmpty()) {
            Map.Entry<SimPos, String> first = clearance.obstacles().entrySet().iterator().next();
            throw new IllegalStateException("Site obstacle at " + first.getKey() + ": " + first.getValue());
        }
        this.autoMergedCount = clearance.autoMergedCover().size();
        List<SimPos> toClear = new ArrayList<>(clearance.toClear().keySet());
        toClear.sort(Comparator.comparingInt(SimPos::y).reversed()
                .thenComparingInt(SimPos::z)
                .thenComparingInt(SimPos::x));
        this.clearanceOrder.addAll(toClear);
        this.initialClearanceCount = toClear.size();
    }

    private static void readTerrainMetadata(JsonObject blueprint,
                                            SimPos origin,
                                            int rotation,
                                            Set<SimPos> foundation,
                                            Set<SimPos> excavation,
                                            List<SimPos> landings) {
        if (blueprint.has("terrain") && blueprint.get("terrain").isJsonObject()) {
            JsonObject terrain = blueprint.getAsJsonObject("terrain");
            if (terrain.has("foundation")) {
                for (JsonElement e : terrain.getAsJsonArray("foundation")) {
                    SimPos rp = InMemoryVoxelWorld.readPos(e.getAsJsonArray()).rotate(rotation);
                    foundation.add(origin.offset(rp.x(), rp.y(), rp.z()));
                }
            }
            if (terrain.has("excavation")) {
                for (JsonElement e : terrain.getAsJsonArray("excavation")) {
                    SimPos rp = InMemoryVoxelWorld.readPos(e.getAsJsonArray()).rotate(rotation);
                    excavation.add(origin.offset(rp.x(), rp.y(), rp.z()));
                }
            }
            if (terrain.has("landings")) {
                for (JsonElement e : terrain.getAsJsonArray("landings")) {
                    SimPos rp = InMemoryVoxelWorld.readPos(e.getAsJsonArray()).rotate(rotation);
                    landings.add(origin.offset(rp.x(), rp.y(), rp.z()));
                }
            }
        }
    }

    public static CpuConstructionSimulator fromM11Fixtures(JsonObject terrainSnapshot,
                                                           JsonObject blueprint,
                                                           JsonObject inventorySnapshot,
                                                           ScheduleMode mode) {
        InMemoryVoxelWorld world = InMemoryVoxelWorld.fromTerrainAndInventory(terrainSnapshot, inventorySnapshot);
        SimPos origin = InMemoryVoxelWorld.readPos(blueprint.getAsJsonArray("origin"));
        int rotation = blueprint.has("rotation") ? blueprint.get("rotation").getAsInt() : 0;

        Set<SimPos> foundation = new HashSet<>();
        Set<SimPos> excavation = new HashSet<>();
        List<SimPos> landings = new ArrayList<>();
        readTerrainMetadata(blueprint, origin, rotation, foundation, excavation, landings);

        List<PhaseClusterScheduler.SimTarget> rawTargets = readBlueprintTargets(blueprint, origin, rotation);

        Map<SimPos, SimBlockState> plannedMap = new LinkedHashMap<>(rawTargets.size() * 2);
        for (PhaseClusterScheduler.SimTarget t : rawTargets) {
            plannedMap.put(t.world(), t.state());
        }
        SimPhysics.ClearancePlan preClear = SimPhysics.planClearance(world, plannedMap, excavation);
        if (!preClear.obstacles().isEmpty()) {
            Map.Entry<SimPos, String> first = preClear.obstacles().entrySet().iterator().next();
            throw new IllegalStateException("Clearance conflict at " + first.getKey() + ": " + first.getValue());
        }
        Map<SimPos, String> supportIssues = SimPhysics.checkStructuralSupport(
                plannedMap,
                preClear.toClear().keySet(),
                (neighborPos, faceTowardTarget) -> world.inBounds(neighborPos)
                        && world.getBlock(neighborPos).isFaceSturdy(faceTowardTarget),
                SimPhysics.DEFAULT_MAX_CANTILEVER_SPAN
        );
        if (!supportIssues.isEmpty()) {
            Map.Entry<SimPos, String> first = supportIssues.entrySet().iterator().next();
            throw new IllegalStateException("Structural support failure at " + first.getKey() + ": " + first.getValue());
        }

        Set<SimPos> clearingSet = preClear.toClear().keySet();
        List<PhaseClusterScheduler.ScheduledTarget> scheduled = mode == ScheduleMode.LEGACY_Y_LAYER
                ? PhaseClusterScheduler.legacyOrder(rawTargets)
                : PhaseClusterScheduler.schedule(rawTargets, foundation, landings, pos -> {
                    for (SimFace f : SimFace.values()) {
                        SimPos nb = pos.relative(f);
                        if (plannedMap.containsKey(nb) || clearingSet.contains(nb)) {
                            continue;
                        }
                        if (world.inBounds(nb) && world.getBlock(nb).canClickForSupport()) {
                            return true;
                        }
                    }
                    return false;
                });

        return new CpuConstructionSimulator(world, scheduled, excavation, inventorySnapshot != null, origin, rotation);
    }

    public static List<PhaseClusterScheduler.SimTarget> readBlueprintTargets(JsonObject planOrBlueprint, SimPos origin) {
        return readBlueprintTargets(planOrBlueprint, origin, 0);
    }

    public static List<PhaseClusterScheduler.SimTarget> readBlueprintTargets(JsonObject planOrBlueprint,
                                                                             SimPos origin,
                                                                             int rotation) {
        List<PhaseClusterScheduler.SimTarget> targets = new ArrayList<>();
        int schema = planOrBlueprint.has("schema_version") ? planOrBlueprint.get("schema_version").getAsInt() : 1;
        if (planOrBlueprint.has("actions")) {
            JsonArray actions = planOrBlueprint.getAsJsonArray("actions");
            for (int i = 0; i < actions.size(); i++) {
                JsonObject action = actions.get(i).getAsJsonObject();
                SimPos local = InMemoryVoxelWorld.readPos(action.getAsJsonArray("local"));
                SimPos rotatedLocal = local.rotate(rotation);
                SimPos worldPos = origin.offset(rotatedLocal.x(), rotatedLocal.y(), rotatedLocal.z());
                SimBlockState state = SimBlockState.fromJson(action).rotate(rotation);
                boolean hasExplicit = schema >= PlanContract.SCHEMA_V2
                        && (action.has("phase") || action.has("cluster_id") || action.has("defer_on_shortage"));
                StepContract sc = hasExplicit ? PlanContract.readStepContract(action, schema) : StepContract.DEFAULT;
                targets.add(new PhaseClusterScheduler.SimTarget(i, local, worldPos, state, sc, hasExplicit));
            }
        } else if (planOrBlueprint.has("blocks")) {
            JsonArray blocks = planOrBlueprint.getAsJsonArray("blocks");
            for (int i = 0; i < blocks.size(); i++) {
                JsonObject row = blocks.get(i).getAsJsonObject();
                SimPos local = new SimPos(
                        row.get("x").getAsInt(),
                        row.get("y").getAsInt(),
                        row.get("z").getAsInt()
                );
                SimPos rotatedLocal = local.rotate(rotation);
                SimPos worldPos = origin.offset(rotatedLocal.x(), rotatedLocal.y(), rotatedLocal.z());
                SimBlockState state = SimBlockState.fromJson(row).rotate(rotation);
                targets.add(new PhaseClusterScheduler.SimTarget(i, local, worldPos, state, StepContract.DEFAULT, false));
            }
        }
        return targets;
    }

    public InMemoryVoxelWorld world() {
        return world;
    }

    public CursorState currentCursorState() {
        BuildPhase curPhase = null;
        String curCluster = null;
        if (cursor < activeQueue.size()) {
            StepContract sc = activeQueue.get(cursor).contract();
            curPhase = sc.phase();
            curCluster = sc.clusterId();
        } else if (!deferredShortageQueue.isEmpty()) {
            StepContract sc = deferredShortageQueue.get(0).contract();
            curPhase = sc.phase();
            curCluster = sc.clusterId();
        }
        int remainingClear = Math.max(0, clearanceOrder.size() - clearanceCursor);
        int totalSteps = clearedBlocks + remainingClear + expectedByWorld.size();
        int processed = Math.min(totalSteps, clearedBlocks + placedBlocks);
        return new CursorState(
                processed,
                totalSteps,
                placedBlocks,
                clearedBlocks,
                deferredShortageQueue.size(),
                curPhase,
                curCluster,
                npcFeet
        );
    }

    /**
     * Hot-swap V1 -> V2 mid-construction on the live InMemoryVoxelWorld, inheriting all already-placed
     * matching blocks without duplicate placement or missed targets while preserving NPC stance & scaffolds.
     */
    public HotSwapSummary applyHotRevision(JsonObject revisedBlueprint, ScheduleMode mode) {
        SimPos revOrigin = revisedBlueprint.has("origin")
                ? InMemoryVoxelWorld.readPos(revisedBlueprint.getAsJsonArray("origin"))
                : this.planOrigin;
        int revRotation = revisedBlueprint.has("rotation") ? revisedBlueprint.get("rotation").getAsInt() : this.planRotation;
        if (!revOrigin.equals(this.planOrigin) || revRotation != this.planRotation) {
            throw new IllegalArgumentException("Hot revision must preserve origin " + planOrigin + " and rotation " + planRotation);
        }

        Set<SimPos> foundation = new HashSet<>();
        Set<SimPos> excavation = new HashSet<>();
        List<SimPos> landings = new ArrayList<>();
        readTerrainMetadata(revisedBlueprint, revOrigin, revRotation, foundation, excavation, landings);

        List<PhaseClusterScheduler.SimTarget> rawTargets = readBlueprintTargets(revisedBlueprint, revOrigin, revRotation);
        Map<SimPos, SimBlockState> newPlannedMap = new LinkedHashMap<>(rawTargets.size() * 2);
        for (PhaseClusterScheduler.SimTarget t : rawTargets) {
            newPlannedMap.put(t.world(), t.state());
        }

        Set<SimPos> pendingClearSet = new HashSet<>();
        for (int i = clearanceCursor; i < clearanceOrder.size(); i++) {
            pendingClearSet.add(clearanceOrder.get(i));
        }
        pendingClearSet.addAll(activeScaffolds);

        Map<SimPos, String> supportIssues = SimPhysics.checkStructuralSupport(
                newPlannedMap,
                pendingClearSet,
                (neighborPos, faceTowardTarget) -> world.inBounds(neighborPos)
                        && !activeScaffolds.contains(neighborPos)
                        && world.getBlock(neighborPos).isFaceSturdy(faceTowardTarget),
                SimPhysics.DEFAULT_MAX_CANTILEVER_SPAN
        );
        if (!supportIssues.isEmpty()) {
            Map.Entry<SimPos, String> first = supportIssues.entrySet().iterator().next();
            throw new IllegalStateException("Hot-revision structural support failure at " + first.getKey() + ": " + first.getValue());
        }

        List<PhaseClusterScheduler.ScheduledTarget> scheduled = mode == ScheduleMode.LEGACY_Y_LAYER
                ? PhaseClusterScheduler.legacyOrder(rawTargets)
                : PhaseClusterScheduler.schedule(rawTargets, foundation, landings, pos -> {
                    for (SimFace f : SimFace.values()) {
                        SimPos nb = pos.relative(f);
                        if (newPlannedMap.containsKey(nb) || pendingClearSet.contains(nb)) {
                            continue;
                        }
                        if (world.inBounds(nb) && world.getBlock(nb).canClickForSupport()) {
                            return true;
                        }
                    }
                    return false;
                });

        Set<SimPos> removalsSet = new HashSet<>();
        int removeCount = 0;
        for (SimPos oldPos : expectedByWorld.keySet()) {
            if (!newPlannedMap.containsKey(oldPos) && !activeScaffolds.contains(oldPos)) {
                SimBlockState actual = world.getBlock(oldPos);
                if (!actual.isAir() && !actual.isReplaceableGroundCover()) {
                    removalsSet.add(oldPos);
                    removeCount++;
                }
            }
        }

        for (BuildPhase p : BuildPhase.values()) {
            placedByPhase.put(p, 0);
        }

        Set<SimPos> unchangedPositions = new HashSet<>(scheduled.size() * 2);
        for (PhaseClusterScheduler.ScheduledTarget st : scheduled) {
            SimPos wp = st.world();
            SimBlockState actual = activeScaffolds.contains(wp) ? SimBlockState.AIR : world.getBlock(wp);
            if (ConnectedStateMatcher.matchesInstalledDoor(actual, st.state())) {
                unchangedPositions.add(wp);
            }
        }
        // Couple 2-block-tall paired targets (doors / double plants) atomically across lower & upper halves.
        for (PhaseClusterScheduler.ScheduledTarget st : scheduled) {
            SimPos wp = st.world();
            if (!unchangedPositions.contains(wp)) {
                continue;
            }
            if (st.state().isDoubleHigh()) {
                SimPos partner = st.state().isUpperHalf() ? wp.below() : wp.above();
                if (newPlannedMap.containsKey(partner) && !unchangedPositions.contains(partner)) {
                    unchangedPositions.remove(wp);
                }
            }
        }
        for (SimPos rem : List.copyOf(removalsSet)) {
            SimBlockState prev = world.getBlock(rem);
            if (prev.isDoubleHigh()) {
                SimPos partner = prev.isUpperHalf() ? rem.below() : rem.above();
                unchangedPositions.remove(partner);
            }
        }

        int keptCount = 0;
        int replaceCount = 0;
        List<PhaseClusterScheduler.ScheduledTarget> nextQueue = new ArrayList<>();
        for (PhaseClusterScheduler.ScheduledTarget st : scheduled) {
            SimPos wp = st.world();
            SimBlockState actual = activeScaffolds.contains(wp) ? SimBlockState.AIR : world.getBlock(wp);
            if (unchangedPositions.contains(wp)) {
                keptCount++;
                placedByPhase.merge(st.contract().phase(), 1, Integer::sum);
            } else {
                if (!actual.isAir() && !actual.isReplaceableGroundCover()) {
                    removalsSet.add(wp);
                    replaceCount++;
                }
                nextQueue.add(st);
            }
        }

        List<SimPos> remainingClearance = new ArrayList<>();
        for (int i = clearanceCursor; i < clearanceOrder.size(); i++) {
            SimPos pos = clearanceOrder.get(i);
            if (!activeScaffolds.contains(pos) && !world.getBlock(pos).isAir()) {
                remainingClearance.add(pos);
            }
        }
        List<SimPos> orderedRemovals = new ArrayList<>(removalsSet);
        orderedRemovals.sort(Comparator.comparingInt(SimPos::y).reversed()
                .thenComparingInt(SimPos::z)
                .thenComparingInt(SimPos::x));
        for (SimPos rem : orderedRemovals) {
            if (!remainingClearance.contains(rem)) {
                remainingClearance.add(rem);
            }
        }

        this.designCells.clear();
        this.designCells.addAll(newPlannedMap.keySet());
        this.expectedByWorld.clear();
        this.expectedByWorld.putAll(newPlannedMap);
        this.clearanceOrder.clear();
        this.clearanceOrder.addAll(remainingClearance);
        this.clearanceCursor = 0;
        this.activeQueue.clear();
        this.activeQueue.addAll(nextQueue);
        this.cursor = 0;
        this.deferredShortageQueue.clear();
        this.deferredShortageSet.clear();
        this.placedBlocks = keptCount;
        this.cachedSafeFeet = null;
        this.cachedEscapeAirCells.clear();
        this.status = "PAUSED";
        this.pauseReason = "revision_approved";

        return new HotSwapSummary(
                newPlannedMap.size(),
                keptCount,
                nextQueue.size(),
                replaceCount,
                removeCount,
                activeScaffolds.size()
        );
    }

    public void restock(SimPos containerPos, Map<String, Integer> items) {
        world.restockContainer(containerPos, items);
    }

    public SimulationMetrics runUntilProcessedCount(int maxProcessedSteps) {
        return runInternal(maxProcessedSteps);
    }

    public SimulationMetrics runUntilBlockedOrComplete() {
        return runInternal(Integer.MAX_VALUE);
    }

    private SimulationMetrics runInternal(int maxProcessedSteps) {
        long t0 = System.nanoTime();
        status = "RUNNING";
        pauseReason = null;
        blockedTarget = null;

        // 1. Site clearance (nearest-neighbor order per elevation layer for efficient site clearing).
        while (clearanceCursor < clearanceOrder.size()) {
            if (clearedBlocks + placedBlocks >= maxProcessedSteps) {
                status = "PAUSED";
                pauseReason = "paused_by_request";
                return snapshotMetrics(t0);
            }
            SimPos pos = pickNearestClearance();
            SimBlockState cur = world.getBlock(pos);
            if (!cur.isAir()) {
                if (!moveToBreakAndClear(pos)) {
                    llmRescueTurns++;
                    status = "PAUSED";
                    pauseReason = "clearance_unreachable";
                    blockedTarget = "clear@" + pos + " id=" + cur.id() + " npc=" + npcFeet;
                    return snapshotMetrics(t0);
                }
                clearedBlocks++;
            }
            clearanceCursor++;
        }

        // 2. Scheduled placement steps.
        int consecutiveDeferrals = 0;
        BuildPhase currentPhase = cursor < activeQueue.size() ? activeQueue.get(cursor).contract().phase() : null;
        while (cursor < activeQueue.size()) {
            if (clearedBlocks + placedBlocks >= maxProcessedSteps) {
                status = "PAUSED";
                pauseReason = "paused_by_request";
                return snapshotMetrics(t0);
            }
            if (activeScaffolds.size() >= 16 && !activeScaffolds.contains(npcFeet.below())
                    && npcFeet.y() <= world.spawn().y() + 2) {
                cleanAllScaffolds();
            }
            VoxelReach.AimHit preverifiedAim = opportunisticClusterSwap();
            PhaseClusterScheduler.ScheduledTarget step = activeQueue.get(cursor);
            if (currentPhase != step.contract().phase()) {
                if (!activeScaffolds.isEmpty()) {
                    cleanAllScaffolds();
                    preverifiedAim = null;
                }
                currentPhase = step.contract().phase();
            }

            if (activeScaffolds.contains(step.world())) {
                reclaimScaffoldColumnDownTo(step.world());
                preverifiedAim = null;
            }
            if (step.state().isPairedLower() && activeScaffolds.contains(step.world().above())) {
                reclaimScaffoldColumnDownTo(step.world().above());
                preverifiedAim = null;
            }
            if (!step.state().isPassable()
                    && activeScaffolds.contains(step.world().below())
                    && hasNonScaffoldSupport(step.world())) {
                reclaimScaffoldColumnBeforeCap(step.world().below());
                preverifiedAim = null;
            }

            SimBlockState actual = world.getBlock(step.world());
            if (ConnectedStateMatcher.matchesInstalledDoor(actual, step.state())) {
                cursor++;
                consecutiveDeferrals = 0;
                continue;
            }

            String neededItem = step.state().primaryItemId();
            int neededUnits = step.state().itemUnits();
            if (survivalSupply && neededItem != null && neededUnits > 0) {
                if (carried.getOrDefault(neededItem, 0) < neededUnits) {
                    preverifiedAim = null;
                    if (!fetchSupplyFor(cursor, neededItem, neededUnits)) {
                        if (step.contract().deferOnShortage()) {
                            deferShortageStepAtCursor();
                            consecutiveDeferrals = 0;
                            continue;
                        }
                        cleanAllScaffolds();
                        status = "PAUSED";
                        pauseReason = "awaiting_materials";
                        blockedTarget = step.local() + " world=" + step.world() + " item=" + neededItem + " npc=" + npcFeet;
                        return snapshotMetrics(t0);
                    }
                }
            }

            boolean placed = (preverifiedAim != null && commitPlacement(step, preverifiedAim))
                    || attemptEmbodiedPlacement(step);
            if (!placed) {
                if (!activeScaffolds.isEmpty()) {
                    cleanAllScaffolds();
                    placed = attemptEmbodiedPlacement(step);
                }
            }
            if (!placed) {
                int rotWindow = countRotationWindow(cursor);
                if (consecutiveDeferrals < rotWindow && rotWindow > 1) {
                    rotateStepWithinPhase(cursor);
                    consecutiveDeferrals++;
                    continue;
                }
                llmRescueTurns++;
                status = "PAUSED";
                pauseReason = "no_reachable_placement_stance";
                blockedTarget = step.local() + " world=" + step.world() + " id=" + step.state().id()
                        + " phase=" + step.contract().phase() + " npc=" + npcFeet;
                return snapshotMetrics(t0);
            }

            consecutiveDeferrals = 0;
            cursor++;
        }

        cleanAllScaffolds();

        if (!deferredShortageQueue.isEmpty()) {
            status = "PAUSED";
            pauseReason = "awaiting_materials";
            return snapshotMetrics(t0);
        }

        closeHandOpenedDoors();
        status = verifyAllTargets() ? "COMPLETED" : "FAILED";
        pauseReason = "COMPLETED".equals(status) ? null : "world_verification_failed";
        return snapshotMetrics(t0);
    }

    private void closeHandOpenedDoors() {
        for (Map.Entry<SimPos, SimBlockState> entry : expectedByWorld.entrySet()) {
            SimBlockState expected = entry.getValue();
            SimBlockState actual = world.getBlock(entry.getKey());
            if (!ConnectedStateMatcher.matches(actual, expected)
                    && ConnectedStateMatcher.matchesInstalledDoor(actual, expected)) {
                world.setBlock(entry.getKey(), expected);
            }
        }
    }

    public SimulationMetrics resumeUntilComplete() {
        if (!deferredShortageQueue.isEmpty()) {
            activeQueue.addAll(deferredShortageQueue);
            deferredShortageQueue.clear();
            deferredShortageSet.clear();
        }
        return runUntilBlockedOrComplete();
    }

    private SimPos pickNearestClearance() {
        int bestIdx = clearanceCursor;
        double bestDist = Double.MAX_VALUE;
        for (int i = clearanceCursor; i < clearanceOrder.size(); i++) {
            SimPos cand = clearanceOrder.get(i);
            if (world.getBlock(cand).isAir()) {
                bestIdx = i;
                break;
            }
            // Prefer upper halves of double plants first, then nearest to NPC.
            double d = cand.distSqr(npcFeet) + (world.getBlock(cand).isUpperHalf() ? 0.0 : 4.0);
            if (d < bestDist) {
                bestDist = d;
                bestIdx = i;
            }
        }
        if (bestIdx != clearanceCursor) {
            SimPos chosen = clearanceOrder.get(bestIdx);
            clearanceOrder.set(bestIdx, clearanceOrder.get(clearanceCursor));
            clearanceOrder.set(clearanceCursor, chosen);
        }
        return clearanceOrder.get(clearanceCursor);
    }

    private VoxelReach.AimHit opportunisticClusterSwap() {
        if (cursor >= activeQueue.size()) {
            return null;
        }
        PhaseClusterScheduler.ScheduledTarget head = activeQueue.get(cursor);
        if (head.state().isUpperHalf()) {
            return null;
        }
        VoxelReach.AimHit headAim = aimFromCurrentStance(head);
        if (headAim != null || head.contract().clusterId() == null) {
            return headAim;
        }
        BuildPhase phase = head.contract().phase();
        int limit = Math.min(activeQueue.size(), cursor + CLUSTER_LOOKAHEAD);
        for (int i = cursor + 1; i < limit; i++) {
            PhaseClusterScheduler.ScheduledTarget cand = activeQueue.get(i);
            if (cand.contract().phase() != phase
                    || (phase == BuildPhase.ROOF && cand.world().y() != head.world().y())) {
                break;
            }
            if (cand.state().isUpperHalf() || cand.state().isPairedLower()
                    || activeScaffolds.contains(cand.world())) {
                continue;
            }
            String item = cand.state().primaryItemId();
            if (survivalSupply && item != null && carried.getOrDefault(item, 0) < cand.state().itemUnits()) {
                continue;
            }
            if (wouldSealOrBuryUnplacedNeighbor(cand.world(), cand.state(), true)) {
                continue;
            }
            VoxelReach.AimHit candAim = aimFromCurrentStance(cand);
            if (candAim != null) {
                activeQueue.remove(i);
                activeQueue.add(cursor, cand);
                return candAim;
            }
        }
        return null;
    }

    private boolean wouldSealOrBuryUnplacedNeighbor(SimPos candPos, SimBlockState candState, boolean forbidBelow) {
        if (candState.isPassable()) {
            return false;
        }
        if (forbidBelow) {
            SimPos below = candPos.below();
            if (expectedByWorld.containsKey(below) && !deferredShortageSet.contains(below)
                    && world.getBlock(below).isAir()) {
                return true;
            }
            if (cursor < activeQueue.size() && activeQueue.get(cursor).contract().phase() == BuildPhase.FURNISHING) {
                for (SimFace dir : SimFace.values()) {
                    SimPos nb = candPos.relative(dir);
                    if (expectedByWorld.containsKey(nb) && !deferredShortageSet.contains(nb)
                            && world.getBlock(nb).isAir()) {
                        return true;
                    }
                }
            }
        }
        for (SimFace face : SimFace.values()) {
            SimPos nb = candPos.relative(face);
            if (!expectedByWorld.containsKey(nb) || deferredShortageSet.contains(nb)
                    || !world.getBlock(nb).isAir()) {
                continue;
            }
            boolean allClosed = true;
            for (SimFace nf : SimFace.values()) {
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

    private VoxelReach.AimHit aimFromCurrentStance(PhaseClusterScheduler.ScheduledTarget step) {
        double dx = (npcFeet.x() + 0.5) - (step.world().x() + 0.5);
        double dy = (npcFeet.y() + VoxelReach.EYE_HEIGHT) - (step.world().y() + 0.5);
        double dz = (npcFeet.z() + 0.5) - (step.world().z() + 0.5);
        if (dx * dx + dy * dy + dz * dz > 38.0) {
            return null;
        }
        if (!world.canStand(npcFeet) || !world.getBlock(step.world()).isAir()
                || wouldSealOrBuryUnplacedNeighbor(step.world(), step.state(), false)) {
            return null;
        }
        boolean replica = step.state().isDoor() || step.state().isTopSlab();
        VoxelReach.AimHit aim = VoxelReach.choosePlacementAim(world, step.world(), step.state(), replica, npcFeet);
        if (aim != null && !wouldTrapWorkerInChamber(npcFeet, step.world(), step.state())) {
            return aim;
        }
        return null;
    }

    private void deferShortageStepAtCursor() {
        PhaseClusterScheduler.ScheduledTarget step = activeQueue.remove(cursor);
        deferredShortageQueue.add(step);
        deferredShortageSet.add(step.world());
        if (step.state().isPairedLower() && cursor < activeQueue.size()) {
            PhaseClusterScheduler.ScheduledTarget next = activeQueue.get(cursor);
            if (next.world().equals(step.world().above()) && next.state().isUpperHalf()) {
                PhaseClusterScheduler.ScheduledTarget upper = activeQueue.remove(cursor);
                deferredShortageQueue.add(upper);
                deferredShortageSet.add(upper.world());
            }
        }
    }

    private boolean inRotationWindow(PhaseClusterScheduler.ScheduledTarget step,
                                     PhaseClusterScheduler.ScheduledTarget cand) {
        BuildPhase phase = step.contract().phase();
        if (cand.contract().phase() != phase) {
            return false;
        }
        if (step.contract().clusterId() == null) {
            return cand.world().y() <= step.world().y();
        }
        if (phase == BuildPhase.ROOF) {
            return cand.world().y() <= step.world().y();
        }
        if (phase == BuildPhase.FURNISHING) {
            return Math.abs(cand.world().y() - step.world().y()) <= 3;
        }
        return cand.world().y() <= step.world().y() + 1;
    }

    private int countRotationWindow(int idx) {
        if (idx >= activeQueue.size()) {
            return 0;
        }
        PhaseClusterScheduler.ScheduledTarget step = activeQueue.get(idx);
        int count = 0;
        for (int i = idx; i < activeQueue.size() && inRotationWindow(step, activeQueue.get(i)); i++) {
            count++;
        }
        return count;
    }

    private void rotateStepWithinPhase(int idx) {
        PhaseClusterScheduler.ScheduledTarget step = activeQueue.get(idx);
        int insertAt = idx + 1;
        while (insertAt < activeQueue.size() && inRotationWindow(step, activeQueue.get(insertAt))) {
            insertAt++;
        }
        if (step.state().isPairedLower() && idx + 1 < activeQueue.size()
                && activeQueue.get(idx + 1).world().equals(step.world().above())) {
            PhaseClusterScheduler.ScheduledTarget lower = activeQueue.remove(idx);
            PhaseClusterScheduler.ScheduledTarget upper = activeQueue.remove(idx);
            int targetIdx = Math.max(idx, insertAt - 2);
            activeQueue.add(targetIdx, lower);
            activeQueue.add(targetIdx + 1, upper);
        } else {
            activeQueue.remove(idx);
            activeQueue.add(Math.max(idx, insertAt - 1), step);
        }
    }

    private boolean fetchSupplyFor(int fromCursor, String primaryItem, int minUnits) {
        if (world.totalStocked(primaryItem) + carried.getOrDefault(primaryItem, 0) < minUnits) {
            return false;
        }
        exitCrawlspaceIfNeeded();
        stepDownFromScaffoldIfStandingOnOne();
        if (activeScaffolds.size() >= 16 && !cleaningScaffolds) {
            cleanAllScaffolds();
        }

        Map<String, Integer> wanted = new LinkedHashMap<>();
        wanted.put(primaryItem, Math.max(minUnits, 64));
        int budget = BATCH_FETCH_LIMIT;
        for (int i = fromCursor; i < activeQueue.size() && budget > 0; i++) {
            PhaseClusterScheduler.ScheduledTarget s = activeQueue.get(i);
            String item = s.state().primaryItemId();
            int units = s.state().itemUnits();
            if (item != null && units > 0) {
                wanted.merge(item, units, Integer::sum);
                budget -= units;
            }
        }
        if (carried.getOrDefault("minecraft:dirt", 0) < 32 && world.totalStocked("minecraft:dirt") > 0) {
            wanted.merge("minecraft:dirt", SCAFFOLD_FETCH_BATCH, Integer::max);
        }

        List<SimPos> chestPositions = new ArrayList<>(world.containers().keySet());
        chestPositions.sort(Comparator.comparingDouble(pos -> pos.distSqr(npcFeet)));

        for (SimPos chestPos : chestPositions) {
            Map<String, Integer> chestBag = world.containers().get(chestPos);
            if (chestBag == null || chestBag.isEmpty()) {
                continue;
            }
            boolean hasNeeded = chestBag.getOrDefault(primaryItem, 0) > 0;
            if (!hasNeeded && carried.getOrDefault(primaryItem, 0) < minUnits) {
                continue;
            }
            if (!navigateToInteractBlock(chestPos, false)) {
                continue;
            }
            int transferredTotal = 0;
            for (Map.Entry<String, Integer> req : wanted.entrySet()) {
                String item = req.getKey();
                int stillNeeded = Math.min(BATCH_FETCH_LIMIT, req.getValue()) - carried.getOrDefault(item, 0);
                if (stillNeeded <= 0) {
                    continue;
                }
                int got = world.withdrawFromContainer(chestPos, item, stillNeeded);
                if (got > 0) {
                    carried.merge(item, got, Integer::sum);
                    transferredTotal += got;
                }
            }
            if (transferredTotal > 0) {
                supplyTrips++;
            }
            if (carried.getOrDefault(primaryItem, 0) >= minUnits) {
                return true;
            }
        }
        return carried.getOrDefault(primaryItem, 0) >= minUnits;
    }

    private boolean ensureScaffoldDirt(int neededRise) {
        if (!survivalSupply) {
            carried.merge("minecraft:dirt", Math.max(SCAFFOLD_FETCH_BATCH, neededRise + DESCENT_DIRT_RESERVE), Integer::sum);
            return true;
        }
        int stockedDirt = world.totalStocked("minecraft:dirt");
        int reserve = stockedDirt + carried.getOrDefault("minecraft:dirt", 0) >= neededRise + DESCENT_DIRT_RESERVE
                ? DESCENT_DIRT_RESERVE : 0;
        int required = neededRise + reserve;
        if (carried.getOrDefault("minecraft:dirt", 0) >= required) {
            return true;
        }
        if (!cleaningScaffolds && !activeScaffolds.isEmpty() && !activeScaffolds.contains(npcFeet.below())) {
            cleanAllScaffolds();
            if (carried.getOrDefault("minecraft:dirt", 0) >= required) {
                return true;
            }
        }
        int want = Math.max(SCAFFOLD_FETCH_BATCH, required);
        if (world.totalStocked("minecraft:dirt") + carried.getOrDefault("minecraft:dirt", 0) < neededRise) {
            return false;
        }
        exitCrawlspaceIfNeeded();
        stepDownFromScaffoldIfStandingOnOne();
        List<SimPos> chests = new ArrayList<>(world.containers().keySet());
        chests.sort(Comparator.comparingDouble(pos -> pos.distSqr(npcFeet)));
        for (SimPos chestPos : chests) {
            if (world.containers().get(chestPos).getOrDefault("minecraft:dirt", 0) <= 0) {
                continue;
            }
            if (!navigateToInteractBlock(chestPos, false)) {
                continue;
            }
            int got = world.withdrawFromContainer(chestPos, "minecraft:dirt",
                    want - carried.getOrDefault("minecraft:dirt", 0));
            if (got > 0) {
                carried.merge("minecraft:dirt", got, Integer::sum);
                supplyTrips++;
            }
            if (carried.getOrDefault("minecraft:dirt", 0) >= neededRise) {
                return true;
            }
        }
        return carried.getOrDefault("minecraft:dirt", 0) >= neededRise;
    }

    private void exitCrawlspaceIfNeeded() {
        if (!world.canStand(npcFeet) && world.canCrawl(npcFeet)) {
            VoxelPathfinder.PathResult exit = VoxelPathfinder.findNearestStandableFromCrawl(world, npcFeet, 512);
            if (exit.reachable()) {
                travelDistance += exit.distance();
                npcFeet = exit.waypoints().get(exit.waypoints().size() - 1);
            }
        }
    }

    private boolean attemptEmbodiedPlacement(PhaseClusterScheduler.ScheduledTarget step) {
        SimPos targetPos = step.world();
        SimBlockState desired = step.state();
        if (wouldSealOrBuryUnplacedNeighbor(targetPos, desired, false)) {
            return false;
        }
        boolean replica = desired.isDoor() || desired.isTopSlab();

        if (!world.canStand(npcFeet) && world.canCrawl(npcFeet)) {
            VoxelReach.AimHit crawlDirect = VoxelReach.chooseCrawlPlacementAim(
                    world, targetPos, desired, replica, npcFeet
            );
            if (crawlDirect != null) {
                return commitPlacement(step, crawlDirect);
            }
            if (attemptCrawlspacePlacement(step, replica, 48)) {
                return true;
            }
            exitCrawlspaceIfNeeded();
        }

        if (world.canStand(npcFeet)) {
            VoxelReach.AimHit direct = VoxelReach.choosePlacementAim(world, targetPos, desired, replica, npcFeet);
            if (direct != null && !wouldTrapWorkerInChamber(npcFeet, targetPos, desired)) {
                return commitPlacement(step, direct);
            }
        }

        List<SimPos> candidates = VoxelReach.candidateStances(world, targetPos, world.standPoint(npcFeet), 1);
        List<SimPos> validStances = new ArrayList<>(candidates.size());
        for (SimPos stance : candidates) {
            if (VoxelReach.choosePlacementAim(world, targetPos, desired, replica, stance) != null) {
                validStances.add(stance);
            }
        }
        if (!validStances.isEmpty() && moveWorkerToAny(validStances, targetPos)) {
            VoxelReach.AimHit verifyAim = VoxelReach.choosePlacementAim(world, targetPos, desired, replica, npcFeet);
            if (verifyAim != null && !wouldTrapWorkerInChamber(npcFeet, targetPos, desired)) {
                return commitPlacement(step, verifyAim);
            }
            // Rare hollow-chamber case: filter out stances that would entomb the worker and retry once.
            List<SimPos> safeStances = new ArrayList<>(validStances.size());
            for (SimPos stance : validStances) {
                if (!stance.equals(npcFeet) && !wouldTrapWorkerInChamber(stance, targetPos, desired)) {
                    safeStances.add(stance);
                }
            }
            if (!safeStances.isEmpty() && moveWorkerToAny(safeStances, targetPos)) {
                VoxelReach.AimHit safeAim = VoxelReach.choosePlacementAim(world, targetPos, desired, replica, npcFeet);
                if (safeAim != null && !wouldTrapWorkerInChamber(npcFeet, targetPos, desired)) {
                    return commitPlacement(step, safeAim);
                }
            }
            validStances = safeStances;
        }

        if (placeViaTemporaryScaffold(step, replica)) {
            return true;
        }
        if (!validStances.isEmpty() && climbOntoPlatformForStances(validStances, step, replica)) {
            return true;
        }
        return step.contract().phase() == BuildPhase.FURNISHING
                && attemptCrawlspacePlacement(step, replica, VoxelPathfinder.MAX_STEPS);
    }

    private boolean attemptCrawlspacePlacement(PhaseClusterScheduler.ScheduledTarget step,
                                               boolean replica,
                                               int maxSteps) {
        SimPos targetPos = step.world();
        SimBlockState desired = step.state();
        List<SimPos> candidates = VoxelReach.candidateCrawlStances(world, targetPos, world.standPoint(npcFeet), 1);
        List<SimPos> crawlStances = new ArrayList<>(candidates.size());
        for (SimPos stance : candidates) {
            if (VoxelReach.chooseCrawlPlacementAim(world, targetPos, desired, replica, stance) != null) {
                crawlStances.add(stance);
            }
        }
        if (crawlStances.isEmpty()) {
            return false;
        }
        if (!world.canOccupy(npcFeet)) {
            stepDownFromScaffoldIfStandingOnOne();
        }
        VoxelPathfinder.MultiGoalResult path = VoxelPathfinder.findPathAllowingCrawl(
                world, npcFeet, crawlStances, targetPos, maxSteps
        );
        if (!path.reachable() && npcFeet.y() > crawlStances.get(0).y() + 1 && world.canStand(npcFeet)) {
            if (descendFromElevationTowards(crawlStances.get(0))) {
                path = VoxelPathfinder.findPathAllowingCrawl(
                        world, npcFeet, crawlStances, targetPos, maxSteps
                );
            }
        }
        if (!path.reachable()) {
            return false;
        }
        travelDistance += path.distance();
        npcFeet = path.goal();
        VoxelReach.AimHit aim = VoxelReach.chooseCrawlPlacementAim(world, targetPos, desired, replica, npcFeet);
        return aim != null && commitPlacement(step, aim);
    }

    /**
     * When a ridge/interior roof block has valid stances on top of a sloped roof whose eaves are >4.5 blocks
     * away horizontally (matching FakePlayersWorker.scaffoldExit), pillar up at an outer eave of that roof wing,
     * step onto the roof eave, and walk up the roof stairs to place the target!
     */
    private boolean climbOntoPlatformForStances(List<SimPos> validStances,
                                                PhaseClusterScheduler.ScheduledTarget step,
                                                boolean replica) {
        SimPos targetPos = step.world();
        SimBlockState desired = step.state();

        Map<SimPos, Double> platformNodes = VoxelPathfinder.reachableWithinRadius(
                world, validStances.get(0), 22, 640
        );
        if (platformNodes.isEmpty()) {
            return false;
        }
        List<SimPos> eaveCandidates = new ArrayList<>(platformNodes.keySet());
        eaveCandidates.sort(Comparator.comparingInt(SimPos::y)
                .thenComparingDouble(pos -> pos.distSqr(npcFeet)));

        record EaveScaffold(SimPos base, int workY, SimPos eaveFeet, int rise, double score) {}
        List<EaveScaffold> routes = new ArrayList<>();

        for (SimPos eaveFeet : eaveCandidates) {
            for (SimFace side : SimFace.HORIZONTAL) {
                int bx = eaveFeet.x() + side.stepX();
                int bz = eaveFeet.z() + side.stepZ();
                int topFeetY = eaveFeet.y();
                SimPos topFeet = new SimPos(bx, topFeetY, bz);
                if (!world.inBounds(topFeet.above()) || !world.isPassable(topFeet)
                        || !world.isPassable(topFeet.above())) {
                    continue;
                }
                int by = topFeetY - 1;
                boolean clearCol = true;
                while (by >= world.areaMin().y()) {
                    SimPos base = new SimPos(bx, by, bz);
                    if (world.canStand(base)) {
                        int rise = topFeetY - by;
                        if (rise >= 1 && clearCol) {
                            double score = rise * 3.0 + base.distSqr(npcFeet) * 0.25;
                            routes.add(new EaveScaffold(base, topFeetY, eaveFeet, rise, score));
                        }
                        break;
                    }
                    if (!canScaffoldCell(base)) {
                        clearCol = false;
                        break;
                    }
                    by--;
                }
            }
        }
        if (routes.isEmpty()) {
            return false;
        }

        routes.sort(Comparator.comparingDouble(EaveScaffold::score));
        Map<Long, EaveScaffold> byBase = new LinkedHashMap<>();
        List<SimPos> allBases = new ArrayList<>();
        int maxRise = 0;
        for (EaveScaffold cand : routes) {
            if (!byBase.containsKey(cand.base.asLong())
                    && VoxelPathfinder.findPathToAny(world, cand.eaveFeet, validStances, targetPos, 192).reachable()) {
                byBase.put(cand.base.asLong(), cand);
                allBases.add(cand.base);
                maxRise = Math.max(maxRise, cand.rise);
                if (allBases.size() >= 12) {
                    break;
                }
            }
        }
        if (allBases.isEmpty()) {
            return false;
        }
        ensureScaffoldDirt(Math.min(maxRise, routes.get(0).rise));
        int haveDirt = survivalSupply ? carried.getOrDefault("minecraft:dirt", 0) : maxRise;
        List<SimPos> affordable = new ArrayList<>(allBases.size());
        for (SimPos b : allBases) {
            if (byBase.get(b.asLong()).rise <= haveDirt) {
                affordable.add(b);
            }
        }
        boolean reachedBase = !affordable.isEmpty() && moveWorkerToAny(affordable, targetPos);
        if (!reachedBase && affordable.size() < allBases.size() && ensureScaffoldDirt(maxRise)) {
            int updatedDirt = survivalSupply ? carried.getOrDefault("minecraft:dirt", 0) : maxRise;
            affordable.clear();
            for (SimPos b : allBases) {
                if (byBase.get(b.asLong()).rise <= updatedDirt) {
                    affordable.add(b);
                }
            }
            reachedBase = !affordable.isEmpty() && moveWorkerToAny(affordable, targetPos);
        }
        if (reachedBase) {
            EaveScaffold chosen = byBase.get(npcFeet.asLong());
            if (chosen != null && ensureScaffoldDirt(chosen.rise) && moveWorkerTo(chosen.base)
                    && pillarUpAtCurrentColumn(chosen.workY)) {
                npcFeet = chosen.eaveFeet;
                travelDistance += 1.0;
                if (moveWorkerToAny(validStances, targetPos)) {
                    VoxelReach.AimHit aim = VoxelReach.choosePlacementAim(world, targetPos, desired, replica, npcFeet);
                    if (aim != null) {
                        return commitPlacement(step, aim);
                    }
                }
            }
        }
        return false;
    }

    private boolean placeViaTemporaryScaffold(PhaseClusterScheduler.ScheduledTarget step, boolean replica) {
        SimPos targetPos = step.world();
        SimBlockState desired = step.state();

        if (activeScaffolds.contains(npcFeet.below())
                && npcFeet.distManhattan(new SimPos(targetPos.x(), npcFeet.y(), targetPos.z())) <= 4) {
            int maxWorkY = Math.min(world.areaMax().y() + 2, targetPos.y() + 1);
            for (int workY = npcFeet.y() + 1; workY <= maxWorkY; workY++) {
                if (canPillarFromTo(npcFeet, workY, targetPos, desired, replica)) {
                    int rise = workY - npcFeet.y();
                    int reserve = (npcFeet.y() - world.spawn().y() > SAFE_LEDGE_DROP) ? 2 : 0;
                    if (!wouldTrapWorkerInChamber(npcFeet, targetPos, desired)
                            && carried.getOrDefault("minecraft:dirt", 0) >= rise + reserve
                            && pillarUpAtCurrentColumn(workY)) {
                        VoxelReach.AimHit aim = VoxelReach.choosePlacementAim(world, targetPos, desired, replica, npcFeet);
                        if (aim != null) {
                            return commitPlacement(step, aim);
                        }
                    }
                    break;
                }
            }
        }

        int maxWorkY = Math.min(world.areaMax().y() + 2, targetPos.y() + 1);
        int minBaseY = Math.max(world.areaMin().y(), targetPos.y() - 28);

        record ScaffoldCandidate(SimPos base, int workY, int rise, double score) {}
        List<ScaffoldCandidate> routes = new ArrayList<>();

        for (int dx = -VoxelReach.STANCE_RADIUS; dx <= VoxelReach.STANCE_RADIUS; dx++) {
            for (int dz = -VoxelReach.STANCE_RADIUS; dz <= VoxelReach.STANCE_RADIUS; dz++) {
                if (dx * dx + dz * dz > 18) {
                    continue;
                }
                int bx = targetPos.x() + dx;
                int bz = targetPos.z() + dz;
                if (bx == targetPos.x() && bz == targetPos.z()) {
                    continue;
                }
                for (int by = maxWorkY - 1; by >= minBaseY; by--) {
                    SimPos base = new SimPos(bx, by, bz);
                    if (!world.canStand(base)) {
                        continue;
                    }
                    int startAimWorkY = Math.max(by + 1, targetPos.y() - 5);
                    boolean columnClear = true;
                    for (int y = by; y < startAimWorkY - 1; y++) {
                        if (!canScaffoldCell(new SimPos(bx, y, bz))) {
                            columnClear = false;
                            break;
                        }
                    }
                    if (!columnClear) {
                        continue;
                    }
                    for (int workY = startAimWorkY; workY <= maxWorkY; workY++) {
                        if (!canScaffoldCell(new SimPos(bx, workY - 1, bz))) {
                            break;
                        }
                        SimPos topFeet = new SimPos(bx, workY, bz);
                        if (!world.inBounds(topFeet.above())
                                || !world.isPassable(topFeet)
                                || !world.isPassable(topFeet.above())) {
                            break;
                        }
                        if (aimFromHypotheticalScaffold(topFeet, workY - 1, targetPos, desired, replica)) {
                            int rise = workY - by;
                            double score = rise * 4.0 + base.distSqr(npcFeet) * 0.25;
                            routes.add(new ScaffoldCandidate(base, workY, rise, score));
                            break;
                        }
                    }
                }
            }
        }

        routes.sort(Comparator.comparingDouble(ScaffoldCandidate::score));
        Map<Long, ScaffoldCandidate> byBase = new LinkedHashMap<>();
        List<SimPos> candidateBases = new ArrayList<>();
        int maxRiseNeeded = 0;
        for (ScaffoldCandidate cand : routes) {
            if (byBase.putIfAbsent(cand.base.asLong(), cand) == null) {
                candidateBases.add(cand.base);
                maxRiseNeeded = Math.max(maxRiseNeeded, cand.rise);
            }
        }
        if (candidateBases.isEmpty()) {
            return false;
        }
        int minRise = routes.get(0).rise;
        if (!ensureScaffoldDirt(minRise)) {
            return false;
        }
        List<SimPos> affordableBases = new ArrayList<>(candidateBases.size());
        int haveDirt = survivalSupply ? carried.getOrDefault("minecraft:dirt", 0) : maxRiseNeeded;
        for (SimPos base : candidateBases) {
            if (byBase.get(base.asLong()).rise <= haveDirt) {
                affordableBases.add(base);
            }
        }
        boolean reached = !affordableBases.isEmpty() && moveWorkerToAny(affordableBases, targetPos);
        if (!reached && affordableBases.size() < candidateBases.size() && ensureScaffoldDirt(maxRiseNeeded)) {
            int updatedDirt = survivalSupply ? carried.getOrDefault("minecraft:dirt", 0) : maxRiseNeeded;
            affordableBases.clear();
            for (SimPos base : candidateBases) {
                if (byBase.get(base.asLong()).rise <= updatedDirt) {
                    affordableBases.add(base);
                }
            }
            reached = !affordableBases.isEmpty() && moveWorkerToAny(affordableBases, targetPos);
        }
        if (reached && wouldTrapWorkerInChamber(npcFeet, targetPos, desired)) {
            List<SimPos> safeAffordable = new ArrayList<>(affordableBases.size());
            for (SimPos base : affordableBases) {
                if (!base.equals(npcFeet) && !wouldTrapWorkerInChamber(base, targetPos, desired)) {
                    safeAffordable.add(base);
                }
            }
            reached = !safeAffordable.isEmpty() && moveWorkerToAny(safeAffordable, targetPos);
        }
        if (reached) {
            ScaffoldCandidate chosen = byBase.get(npcFeet.asLong());
            if (chosen != null && ensureScaffoldDirt(chosen.rise) && moveWorkerTo(chosen.base)
                    && pillarUpAtCurrentColumn(chosen.workY)) {
                VoxelReach.AimHit aim = VoxelReach.choosePlacementAim(world, targetPos, desired, replica, npcFeet);
                if (aim != null) {
                    return commitPlacement(step, aim);
                }
            }
        }
        return false;
    }

    private boolean canPillarFromTo(SimPos startFeet, int workY, SimPos targetPos,
                                    SimBlockState desired, boolean replica) {
        int x = startFeet.x();
        int z = startFeet.z();
        for (int y = startFeet.y(); y < workY; y++) {
            if (!canScaffoldCell(new SimPos(x, y, z))) {
                return false;
            }
        }
        SimPos topFeet = new SimPos(x, workY, z);
        if (!world.inBounds(topFeet.above()) || !world.isPassable(topFeet) || !world.isPassable(topFeet.above())) {
            return false;
        }
        return aimFromHypotheticalScaffold(topFeet, workY - 1, targetPos, desired, replica);
    }

    private SimPos resolveScaffoldBaseFeet(SimPos feet) {
        SimPos cur = feet;
        while (activeScaffolds.contains(cur.below())) {
            cur = cur.below();
        }
        return cur;
    }

    private boolean wouldTrapWorkerInChamber(SimPos stanceFeet, SimPos targetPos, SimBlockState desired) {
        if (desired.isPassable() || desired.isHandOpenableDoor()) {
            return false;
        }
        SimPos checkFeet = resolveScaffoldBaseFeet(stanceFeet);
        if (checkFeet.equals(world.spawn())) {
            return false;
        }
        if (checkFeet.y() <= world.spawn().y() + 2 && isOpenToSkyExcluding(checkFeet, targetPos, desired)) {
            return false;
        }
        int curDirt = survivalSupply ? Math.min(2, carried.getOrDefault("minecraft:dirt", 0)) : 2;
        SimPos upperPos = desired.isPairedLower() ? targetPos.above() : null;
        if (checkFeet.equals(cachedSafeFeet)
                && curDirt >= cachedSafeDirt
                && scaffoldsReclaimed == cachedScaffoldsReclaimed
                && !cachedEscapeAirCells.contains(targetPos.asLong())
                && (upperPos == null || !cachedEscapeAirCells.contains(upperPos.asLong()))) {
            return false;
        }
        SimBlockState prevMain = world.getBlock(targetPos);
        SimBlockState prevUpper = upperPos != null ? world.getBlock(upperPos) : null;
        world.setBlock(targetPos, desired);
        if (upperPos != null) {
            world.setBlock(upperPos, desired);
        }
        try {
            for (SimFace side : SimFace.HORIZONTAL) {
                SimPos l = findColumnLanding(checkFeet, side);
                if (l != null && l.y() < checkFeet.y() && checkFeet.y() - l.y() <= SAFE_LEDGE_DROP
                        && (l.equals(world.spawn()) || isOpenToSky(l))) {
                    recordEscapeCertificate(checkFeet, curDirt, null, -1, l);
                    return false;
                }
            }
            return !canEscapeChamber(checkFeet, curDirt);
        } finally {
            world.setBlock(targetPos, prevMain);
            if (upperPos != null) {
                world.setBlock(upperPos, prevUpper);
            }
        }
    }

    private void recordEscapeCertificate(SimPos checkFeet, int curDirt,
                                         SimPos[] q, int endIdx, SimPos landing) {
        cachedSafeFeet = checkFeet;
        cachedSafeDirt = curDirt;
        cachedScaffoldsReclaimed = scaffoldsReclaimed;
        cachedEscapeAirCells.clear();
        addStandAirVoxels(checkFeet);
        int idx = endIdx;
        while (q != null && idx >= 0) {
            SimPos wp = q[idx];
            addStandAirVoxels(wp);
            int pIdx = chamberParent[idx];
            if (pIdx >= 0) {
                SimPos prev = q[pIdx];
                if (wp.y() < prev.y()) {
                    for (int y = wp.y(); y <= prev.y() + 1; y++) {
                        cachedEscapeAirCells.add(new SimPos(wp.x(), y, wp.z()).asLong());
                    }
                }
            }
            idx = pIdx;
        }
        if (landing != null) {
            SimPos edge = (q != null && endIdx >= 0) ? q[endIdx] : checkFeet;
            for (int y = landing.y(); y <= edge.y() + 1; y++) {
                cachedEscapeAirCells.add(new SimPos(landing.x(), y, landing.z()).asLong());
            }
            addSkyColumnAirVoxels(landing);
        } else if (q != null && endIdx >= 0) {
            addSkyColumnAirVoxels(q[endIdx]);
        }
    }

    private void addStandAirVoxels(SimPos pos) {
        cachedEscapeAirCells.add(pos.asLong());
        cachedEscapeAirCells.add(pos.above().asLong());
        cachedEscapeAirCells.add(pos.above(2).asLong());
    }

    private void addSkyColumnAirVoxels(SimPos pos) {
        for (int y = pos.y(); y <= world.areaMax().y() + 1; y++) {
            cachedEscapeAirCells.add(new SimPos(pos.x(), y, pos.z()).asLong());
        }
    }

    private boolean canActuallyDropFromTo(SimPos edge, SimPos landing) {
        int drop = edge.y() - landing.y();
        if (drop <= SAFE_LEDGE_DROP) {
            return true;
        }
        int curY = edge.y();
        int cushions = 0;
        while (curY - landing.y() > SAFE_LEDGE_DROP) {
            int dirtY = curY - 4;
            if (!canScaffoldCell(new SimPos(landing.x(), dirtY, landing.z()))) {
                return false;
            }
            cushions++;
            curY = dirtY + 1;
        }
        return !survivalSupply || carried.getOrDefault("minecraft:dirt", 0) >= Math.min(2, cushions);
    }

    private boolean canEscapeChamber(SimPos startFeet, int curDirt) {
        final int escapeQuota = 80;
        chamberVisited.clear();
        chamberVisited.add(startFeet.asLong());
        int head = 0;
        int tail = 0;
        chamberQueue[0] = startFeet;
        chamberParent[0] = -1;
        tail = 1;

        int[] dxArr = {0, 0, -1, 1};
        int[] dzArr = {-1, 1, 0, 0};

        while (head < tail && chamberVisited.size() < escapeQuota) {
            int curIdx = head++;
            SimPos cur = chamberQueue[curIdx];
            if (cur.equals(world.spawn())) {
                recordEscapeCertificate(startFeet, curDirt, chamberQueue, curIdx, null);
                return true;
            }
            if (activeScaffolds.contains(cur.below())) {
                SimPos scBase = resolveScaffoldBaseFeet(cur);
                if (chamberVisited.add(scBase.asLong()) && tail < chamberQueue.length) {
                    chamberQueue[tail] = scBase;
                    chamberParent[tail] = curIdx;
                    tail++;
                }
            }
            if (cur.y() <= world.spawn().y() + 2 && isOpenToSky(cur)) {
                recordEscapeCertificate(startFeet, curDirt, chamberQueue, curIdx, null);
                return true;
            }
            for (SimFace side : SimFace.HORIZONTAL) {
                SimPos landing = findColumnLanding(cur, side);
                if (landing != null && landing.y() < cur.y()
                        && canActuallyDropFromTo(cur, landing)
                        && (landing.equals(world.spawn()) || isOpenToSky(landing))) {
                    recordEscapeCertificate(startFeet, curDirt, chamberQueue, curIdx, landing);
                    return true;
                }
            }
            double curStandY = world.standY(cur);
            boolean headJump = world.isPassable(cur.above(2));
            for (int d = 0; d < 4; d++) {
                int nx = cur.x() + dxArr[d];
                int nz = cur.z() + dzArr[d];
                SimPos next = stepInChamber(cur, curStandY, headJump, nx, nz);
                if (next != null && chamberVisited.add(next.asLong())) {
                    if (tail < chamberQueue.length) {
                        chamberQueue[tail] = next;
                        chamberParent[tail] = curIdx;
                        tail++;
                    }
                    if (chamberVisited.size() >= escapeQuota || tail >= chamberQueue.length) {
                        cachedSafeFeet = startFeet;
                        cachedSafeDirt = curDirt;
                        cachedScaffoldsReclaimed = scaffoldsReclaimed;
                        cachedEscapeAirCells.clear();
                        for (int i = 0; i < tail; i++) {
                            addStandAirVoxels(chamberQueue[i]);
                        }
                        return true;
                    }
                }
            }
        }
        return chamberVisited.size() >= escapeQuota;
    }

    private SimPos stepInChamber(SimPos from, double fromStandY, boolean headJump, int nx, int nz) {
        int fy = from.y();
        SimPos flat = new SimPos(nx, fy, nz);
        if (world.canTraverse(flat)) {
            double rise = world.standY(flat) - fromStandY;
            if (rise <= 1.001 && rise >= -1.001 && (rise <= 0.501 || headJump)) {
                return flat;
            }
        }
        SimPos up = new SimPos(nx, fy + 1, nz);
        if ((headJump || world.getBlock(up.below()).hasStepTread()) && world.canTraverse(up)) {
            double rise = world.standY(up) - fromStandY;
            if (rise <= 1.001 && rise >= -0.5) {
                return up;
            }
        }
        if (!world.isTraversableFoot(flat)) {
            return null;
        }
        boolean headOpen = world.isTraversableFoot(flat.above());
        boolean fromStair = world.getBlock(from.below()).hasStepTread();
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

    private boolean isOpenToSky(SimPos feet) {
        int maxY = world.areaMax().y() + 2;
        for (int y = feet.y() + 2; y <= maxY; y++) {
            if (world.inBounds(feet.x(), y, feet.z()) && !world.getBlock(feet.x(), y, feet.z()).isPassable()) {
                return false;
            }
        }
        return true;
    }

    private boolean isOpenToSkyExcluding(SimPos feet, SimPos targetPos, SimBlockState desired) {
        if (targetPos.x() == feet.x() && targetPos.z() == feet.z() && targetPos.y() >= feet.y() + 2
                && !desired.isPassable()) {
            return false;
        }
        return isOpenToSky(feet);
    }

    private boolean aimFromHypotheticalScaffold(SimPos topFeet, int topDirtY,
                                                SimPos targetPos, SimBlockState desired, boolean replica) {
        SimPos dirtPos = new SimPos(topFeet.x(), topDirtY, topFeet.z());
        SimBlockState prev = world.getBlock(dirtPos);
        world.setBlock(dirtPos, SimBlockState.DIRT);
        try {
            return VoxelReach.choosePlacementAim(world, targetPos, desired, replica, topFeet) != null;
        } finally {
            world.setBlock(dirtPos, prev);
        }
    }

    private boolean canScaffoldCell(SimPos pos) {
        // Allow temporary scaffolds in air or replaceable grass inside not-yet-placed designCells!
        SimBlockState s = world.getBlock(pos);
        return world.canBuildAt(pos) && (s.isAir() || s.isReplaceableGroundCover());
    }

    private boolean pillarUpAtCurrentColumn(int targetWorkY) {
        while (npcFeet.y() < targetWorkY) {
            SimPos placeAt = npcFeet;
            if (!canScaffoldCell(placeAt) || !world.isPassable(placeAt.above())
                    || !world.isPassable(placeAt.above(2))) {
                return false;
            }
            if (survivalSupply) {
                int have = carried.getOrDefault("minecraft:dirt", 0);
                if (have <= 0) {
                    return false;
                }
                carried.put("minecraft:dirt", have - 1);
            }
            world.setBlock(placeAt, SimBlockState.DIRT);
            activeScaffolds.add(placeAt);
            scaffoldsPlaced++;
            npcFeet = placeAt.above();
            travelDistance += 1.0;
        }
        return true;
    }

    private boolean commitPlacement(PhaseClusterScheduler.ScheduledTarget step, VoxelReach.AimHit aim) {
        SimBlockState clickedSupport = world.getBlock(aim.clicked());
        if (clickedSupport.isInteractive() && !aim.secondaryUse()) {
            furnitureSwallowedEvents++;
            return false;
        }
        if (aim.secondaryUse()) {
            sneakPlacements++;
        }

        String item = step.state().primaryItemId();
        int units = step.state().itemUnits();
        if (survivalSupply && item != null && units > 0) {
            int have = carried.getOrDefault(item, 0);
            if (have < units) {
                return false;
            }
            carried.put(item, have - units);
        }

        if (!activeScaffolds.contains(step.world())
                && ConnectedStateMatcher.matches(world.getBlock(step.world()), step.state())) {
            duplicatePlacements++;
        }
        world.setBlock(step.world(), step.state());
        placedBlocks++;
        placedByPhase.merge(step.contract().phase(), 1, Integer::sum);

        if (step.state().isPairedLower()) {
            SimPos upperPos = step.world().above();
            SimBlockState expectedUpper = expectedByWorld.get(upperPos);
            if (expectedUpper == null) {
                Map<String, String> upProps = new LinkedHashMap<>(step.state().properties());
                upProps.put("half", "upper");
                expectedUpper = SimBlockState.of(step.state().id(), upProps);
            }
            world.setBlock(upperPos, expectedUpper);
            placedBlocks++;
            placedByPhase.merge(step.contract().phase(), 1, Integer::sum);
        }
        return true;
    }

    private boolean moveWorkerToAny(List<SimPos> goalStances, SimPos targetCenter) {
        if (goalStances.isEmpty()) {
            return false;
        }
        for (SimPos g : goalStances) {
            if (npcFeet.equals(g) && world.canStand(g)) {
                return true;
            }
        }
        if (activeScaffolds.contains(npcFeet.below())) {
            SimPos oldTopSc = npcFeet.below();
            // If goal is at roof/elevated height right next to our scaffold top, step onto the roof first!
            if (targetCenter != null && targetCenter.y() >= npcFeet.y() - 3) {
                VoxelPathfinder.MultiGoalResult ontoPlatform = VoxelPathfinder.findPathToAny(
                        world, npcFeet, goalStances, targetCenter, 64
                );
                if (ontoPlatform.reachable()) {
                    List<SimPos> wps = ontoPlatform.waypoints();
                    SimPos rimFeet = wps.size() >= 2 ? wps.get(1) : ontoPlatform.goal();
                    reclaimExposedScaffoldColumnFromRim(rimFeet, oldTopSc.x(), oldTopSc.z(), oldTopSc.y());
                    travelDistance += ontoPlatform.distance();
                    npcFeet = ontoPlatform.goal();
                    reclaimExposedScaffoldColumnFromRim(npcFeet, oldTopSc.x(), oldTopSc.z(), oldTopSc.y());
                    return true;
                }
            }
            stepDownFromScaffoldIfStandingOnOne();
        }
        VoxelPathfinder.MultiGoalResult direct = VoxelPathfinder.findPathToAny(
                world, npcFeet, goalStances, targetCenter, VoxelPathfinder.MAX_STEPS
        );
        if (direct.reachable()) {
            travelDistance += direct.distance();
            npcFeet = direct.goal();
            return true;
        }
        SimPos repGoal = goalStances.get(0);
        if (npcFeet.y() > repGoal.y() + 1 && descendFromElevationTowards(repGoal)) {
            VoxelPathfinder.MultiGoalResult afterDescent = VoxelPathfinder.findPathToAny(
                    world, npcFeet, goalStances, targetCenter, VoxelPathfinder.MAX_STEPS
            );
            if (afterDescent.reachable()) {
                travelDistance += afterDescent.distance();
                npcFeet = afterDescent.goal();
                return true;
            }
        }
        return false;
    }

    private boolean moveWorkerTo(SimPos goalFeet) {
        if (npcFeet.equals(goalFeet)) {
            return true;
        }
        return moveWorkerToAny(List.of(goalFeet), goalFeet);
    }

    private boolean descendFromElevationTowards(SimPos targetHint) {
        // 1. If ANY active temporary scaffold column tip is reachable along this roof/platform, walk to it and step down!
        if (!activeScaffolds.isEmpty()) {
            List<SimPos> tipStances = new ArrayList<>();
            for (SimPos sc : activeScaffolds) {
                if (!activeScaffolds.contains(sc.above()) && world.canStand(sc.above())
                        && sc.above().y() > targetHint.y()) {
                    tipStances.add(sc.above());
                }
            }
            if (!tipStances.isEmpty()) {
                tipStances.sort(Comparator.comparingDouble(pos -> pos.distSqr(npcFeet)));
                VoxelPathfinder.MultiGoalResult toTip = VoxelPathfinder.findPathToAny(
                        world, npcFeet, tipStances, npcFeet, VoxelPathfinder.MAX_STEPS
                );
                if (toTip.reachable()) {
                    travelDistance += toTip.distance();
                    npcFeet = toTip.goal();
                    stepDownFromScaffoldIfStandingOnOne();
                    if (npcFeet.y() <= targetHint.y() + 2) {
                        return true;
                    }
                }
            }
        }

        // 2. Multi-hop ledge descent (<= 6 safe drop, matching FakePlayersWorker.startDescent, or leapfrog dirt cushion)
        //    using ONE single bounded local Dijkstra from npcFeet (~0.02ms instead of per-edge A*).
        boolean descendedAny = false;
        for (int hop = 0; hop < 8 && npcFeet.y() > targetHint.y() + 1; hop++) {
            Map<SimPos, Double> reachableEdges = VoxelPathfinder.reachableWithinRadius(world, npcFeet, 16, 512);
            SimPos bestEdge = null;
            SimPos bestLanding = null;
            double bestDistToEdge = 0.0;
            double bestScore = Double.MAX_VALUE;

            for (Map.Entry<SimPos, Double> entry : reachableEdges.entrySet()) {
                SimPos edge = entry.getKey();
                SimPos foundLanding = null;
                for (SimFace side : SimFace.HORIZONTAL) {
                    SimPos l = findColumnLanding(edge, side);
                    if (l != null && l.y() < npcFeet.y() && canActuallyDropFromTo(edge, l)) {
                        if (foundLanding == null || l.y() < foundLanding.y()) {
                            foundLanding = l;
                        }
                    }
                }
                if (foundLanding == null) {
                    continue;
                }
                double distToEdge = entry.getValue();
                double score = distToEdge * 1.5
                        + foundLanding.distSqr(targetHint) * 0.2
                        + (foundLanding.y() - targetHint.y()) * 6.0;
                if (score < bestScore) {
                    bestScore = score;
                    bestEdge = edge;
                    bestLanding = foundLanding;
                    bestDistToEdge = distToEdge;
                }
            }

            if (bestEdge == null || bestLanding == null) {
                break;
            }
            travelDistance += bestDistToEdge;
            npcFeet = bestEdge;

            int colX = bestLanding.x();
            int colZ = bestLanding.z();
            while (npcFeet.y() - bestLanding.y() > SAFE_LEDGE_DROP) {
                int dirtY = npcFeet.y() - 4;
                SimPos cushionDirt = new SimPos(colX, dirtY, colZ);
                if (!canScaffoldCell(cushionDirt)) {
                    break;
                }
                if (survivalSupply) {
                    int have = carried.getOrDefault("minecraft:dirt", 0);
                    if (have <= 0) {
                        break;
                    }
                    carried.put("minecraft:dirt", have - 1);
                }
                world.setBlock(cushionDirt, SimBlockState.DIRT);
                activeScaffolds.add(cushionDirt);
                scaffoldsPlaced++;
                npcFeet = cushionDirt.above();
                travelDistance += 3.2;

                // Reclaim overhead leapfrog cushions within 4.5 reach so 1-2 dirt blocks descend any tower height!
                for (int ry = npcFeet.y() + 2; ry <= npcFeet.y() + 5; ry++) {
                    SimPos overhead = new SimPos(colX, ry, colZ);
                    if (activeScaffolds.remove(overhead)) {
                        world.setBlock(overhead, SimBlockState.AIR);
                        scaffoldsReclaimed++;
                        if (survivalSupply) {
                            carried.merge("minecraft:dirt", 1, Integer::sum);
                        }
                    }
                }
            }
            if (npcFeet.y() - bestLanding.y() > SAFE_LEDGE_DROP) {
                break;
            }
            int drop = Math.max(1, npcFeet.y() - bestLanding.y());
            npcFeet = bestLanding;
            travelDistance += 1.0 + drop;
            descendedAny = true;

            for (int ry = bestLanding.y() + 1; ry <= bestLanding.y() + 7; ry++) {
                SimPos overhead = new SimPos(colX, ry, colZ);
                if (activeScaffolds.remove(overhead)) {
                    world.setBlock(overhead, SimBlockState.AIR);
                    scaffoldsReclaimed++;
                    if (survivalSupply) {
                        carried.merge("minecraft:dirt", 1, Integer::sum);
                    }
                }
            }
        }
        return descendedAny;
    }

    private SimPos findColumnLanding(SimPos edge, SimFace side) {
        int cx = edge.x() + side.stepX();
        int cz = edge.z() + side.stepZ();
        if (!world.isTraversableFoot(new SimPos(cx, edge.y(), cz))
                || !world.isTraversableFoot(new SimPos(cx, edge.y() + 1, cz))) {
            return null;
        }
        for (int y = edge.y() - 1; y >= world.areaMin().y(); y--) {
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

    private void stepDownFromScaffoldIfStandingOnOne() {
        while (activeScaffolds.contains(npcFeet.below())) {
            SimPos underfoot = npcFeet.below();
            world.setBlock(underfoot, SimBlockState.AIR);
            activeScaffolds.remove(underfoot);
            scaffoldsReclaimed++;
            if (survivalSupply) {
                carried.merge("minecraft:dirt", 1, Integer::sum);
            }
            npcFeet = underfoot;
            travelDistance += 1.0;
        }
    }

    private boolean hasNonScaffoldSupport(SimPos pos) {
        for (SimFace face : SimFace.values()) {
            SimPos nb = pos.relative(face);
            if (activeScaffolds.contains(nb) || !world.inBounds(nb)) {
                continue;
            }
            if (world.getBlock(nb).canClickForSupport()) {
                return true;
            }
            if (face != SimFace.DOWN) {
                SimBlockState planned = expectedByWorld.get(nb);
                if (planned != null && planned.canClickForSupport()) {
                    return true;
                }
            }
        }
        return false;
    }

    private void reclaimScaffoldColumnBeforeCap(SimPos topScaffold) {
        int colX = topScaffold.x();
        int colZ = topScaffold.z();
        for (int pass = 0; pass < 4; pass++) {
            SimPos highest = null;
            for (int y = topScaffold.y(); y >= topScaffold.y() - 5; y--) {
                SimPos cand = new SimPos(colX, y, colZ);
                if (activeScaffolds.contains(cand)) {
                    highest = cand;
                    break;
                }
            }
            if (highest == null) {
                return;
            }
            if (world.canStand(npcFeet)
                    && !(npcFeet.x() == colX && npcFeet.z() == colZ)
                    && VoxelReach.chooseBreakAim(world, highest, npcFeet, true) != null) {
                reclaimExposedScaffoldColumnFromRim(npcFeet, colX, colZ, highest.y());
                continue;
            }
            List<SimPos> rimStances = new ArrayList<>();
            for (SimPos stance : VoxelReach.candidateStances(world, highest, world.standPoint(npcFeet), 3)) {
                if (!(stance.x() == colX && stance.z() == colZ)
                        && VoxelReach.chooseBreakAim(world, highest, stance, true) != null) {
                    rimStances.add(stance);
                }
            }
            if (!rimStances.isEmpty() && moveWorkerToAny(rimStances, highest)) {
                reclaimExposedScaffoldColumnFromRim(npcFeet, colX, colZ, highest.y());
                continue;
            }
            reclaimScaffoldColumnDownTo(highest);
            return;
        }
    }

    private void reclaimExposedScaffoldColumnFromRim(SimPos rimStance, int colX, int colZ, int topY) {
        if (!world.canStand(rimStance) || (rimStance.x() == colX && rimStance.z() == colZ)) {
            return;
        }
        for (int y = topY; y >= topY - 5; y--) {
            SimPos sc = new SimPos(colX, y, colZ);
            if (!activeScaffolds.contains(sc)) {
                continue;
            }
            if (VoxelReach.chooseBreakAim(world, sc, rimStance, true) != null) {
                world.setBlock(sc, SimBlockState.AIR);
                activeScaffolds.remove(sc);
                scaffoldsReclaimed++;
                if (survivalSupply) {
                    carried.merge("minecraft:dirt", 1, Integer::sum);
                }
            } else {
                break;
            }
        }
    }

    private void reclaimScaffoldColumnDownTo(SimPos targetCell) {
        int topY = targetCell.y();
        while (activeScaffolds.contains(new SimPos(targetCell.x(), topY + 1, targetCell.z()))) {
            topY++;
        }
        int minY = targetCell.y();
        while (activeScaffolds.contains(new SimPos(targetCell.x(), minY - 1, targetCell.z()))) {
            minY--;
        }
        SimPos topScaffold = new SimPos(targetCell.x(), topY, targetCell.z());
        SimPos baseFeet = new SimPos(targetCell.x(), minY, targetCell.z());
        if (world.canStand(topScaffold.above()) && moveWorkerTo(topScaffold.above())) {
            int stopY = canEscapeChamber(baseFeet, 2) ? minY : targetCell.y();
            while (activeScaffolds.contains(npcFeet.below()) && npcFeet.below().y() >= stopY) {
                SimPos underfoot = npcFeet.below();
                world.setBlock(underfoot, SimBlockState.AIR);
                activeScaffolds.remove(underfoot);
                scaffoldsReclaimed++;
                if (survivalSupply) {
                    carried.merge("minecraft:dirt", 1, Integer::sum);
                }
                npcFeet = underfoot;
                travelDistance += 1.0;
            }
            if (stopY > minY) {
                for (SimFace dir : SimFace.HORIZONTAL) {
                    SimPos rim = npcFeet.relative(dir);
                    if (world.canStand(rim)) {
                        npcFeet = rim;
                        travelDistance += 1.0;
                        reclaimExposedScaffoldColumnFromRim(rim, targetCell.x(), targetCell.z(), stopY - 1);
                        break;
                    }
                }
            }
            return;
        }
        for (int y = topY; y >= targetCell.y(); y--) {
            SimPos scPos = new SimPos(targetCell.x(), y, targetCell.z());
            if (!activeScaffolds.contains(scPos)) {
                continue;
            }
            if (npcFeet.equals(scPos.above())) {
                world.setBlock(scPos, SimBlockState.AIR);
                activeScaffolds.remove(scPos);
                scaffoldsReclaimed++;
                if (survivalSupply) {
                    carried.merge("minecraft:dirt", 1, Integer::sum);
                }
                npcFeet = scPos;
                travelDistance += 1.0;
            } else if (navigateToInteractBlock(scPos, true)) {
                world.setBlock(scPos, SimBlockState.AIR);
                activeScaffolds.remove(scPos);
                scaffoldsReclaimed++;
                if (survivalSupply) {
                    carried.merge("minecraft:dirt", 1, Integer::sum);
                }
            }
        }
    }

    private void cleanAllScaffolds() {
        if (cleaningScaffolds) {
            return;
        }
        cleaningScaffolds = true;
        try {
            exitCrawlspaceIfNeeded();
            stepDownFromScaffoldIfStandingOnOne();
            if (activeScaffolds.isEmpty()) {
                return;
            }
            boolean movedToSpawn = false;
            int guard = activeScaffolds.size() * 4 + 24;
            while (!activeScaffolds.isEmpty() && guard-- > 0) {
                exitCrawlspaceIfNeeded();
                stepDownFromScaffoldIfStandingOnOne();
                if (activeScaffolds.isEmpty()) {
                    break;
                }
                // Pass 1: step onto any reachable scaffold tip or break any scaffold reachable in ONE multi-goal search!
                List<SimPos> ordered = new ArrayList<>(activeScaffolds);
                ordered.sort(Comparator.comparingInt(SimPos::y).reversed());
                boolean brokeImmediate = false;
                for (SimPos sc : ordered) {
                    if (world.canStand(npcFeet) && VoxelReach.chooseBreakAim(world, sc, npcFeet, true) != null) {
                        world.setBlock(sc, SimBlockState.AIR);
                        activeScaffolds.remove(sc);
                        scaffoldsReclaimed++;
                        if (survivalSupply) {
                            carried.merge("minecraft:dirt", 1, Integer::sum);
                        }
                        brokeImmediate = true;
                        break;
                    }
                }
                if (brokeImmediate) {
                    continue;
                }

                List<SimPos> tipStances = new ArrayList<>();
                for (SimPos sc : ordered) {
                    if (!activeScaffolds.contains(sc.above()) && world.canStand(sc.above())) {
                        tipStances.add(sc.above());
                    }
                }
                if (!tipStances.isEmpty() && moveWorkerToAny(tipStances, ordered.get(0))) {
                    stepDownFromScaffoldIfStandingOnOne();
                    continue;
                }

                if (!movedToSpawn && npcFeet.y() > world.spawn().y() + 2 && world.canStand(world.spawn())) {
                    movedToSpawn = true;
                    moveWorkerTo(world.spawn());
                    continue;
                }

                Map<Long, SimPos> targetByStance = new LinkedHashMap<>();
                List<SimPos> breakStances = new ArrayList<>();
                for (SimPos sc : ordered) {
                    for (SimPos stance : VoxelReach.candidateStances(world, sc, null, 2)) {
                        if (!targetByStance.containsKey(stance.asLong())
                                && VoxelReach.chooseBreakAim(world, sc, stance, true) != null) {
                            targetByStance.put(stance.asLong(), sc);
                            breakStances.add(stance);
                        }
                    }
                }
                if (!breakStances.isEmpty() && moveWorkerToAny(breakStances, ordered.get(0))) {
                    SimPos hitSc = targetByStance.get(npcFeet.asLong());
                    if (hitSc != null && activeScaffolds.remove(hitSc)) {
                        world.setBlock(hitSc, SimBlockState.AIR);
                        scaffoldsReclaimed++;
                        if (survivalSupply) {
                            carried.merge("minecraft:dirt", 1, Integer::sum);
                        }
                        continue;
                    }
                }

                // Pass 2: try reclaiming ANY remaining scaffold column from its ground base (carve 2-high entry & tunnel up)
                //         or via an adjacent access scaffold across all remaining columns!
                boolean progressedPass2 = false;
                Set<Long> triedCols = new HashSet<>();
                for (SimPos sc : ordered) {
                    long colKey = (((long) sc.x()) << 32) ^ (sc.z() & 0xFFFFFFFFL);
                    if (triedCols.add(colKey) && reclaimOverhungScaffoldColumn(sc.x(), sc.z())) {
                        progressedPass2 = true;
                        break;
                    }
                }
                if (progressedPass2) {
                    continue;
                }
                for (SimPos sc : ordered) {
                    if (navigateToInteractBlock(sc, true)) {
                        world.setBlock(sc, SimBlockState.AIR);
                        activeScaffolds.remove(sc);
                        scaffoldsReclaimed++;
                        if (survivalSupply) {
                            carried.merge("minecraft:dirt", 1, Integer::sum);
                        }
                        stepDownFromScaffoldIfStandingOnOne();
                        progressedPass2 = true;
                        break;
                    }
                }
                if (!progressedPass2) {
                    break;
                }
            }
            exitCrawlspaceIfNeeded();
            stepDownFromScaffoldIfStandingOnOne();
        } finally {
            cleaningScaffolds = false;
        }
    }

    private boolean reclaimOverhungScaffoldColumn(int colX, int colZ) {
        int minScY = Integer.MAX_VALUE;
        int maxScY = Integer.MIN_VALUE;
        for (SimPos sc : activeScaffolds) {
            if (sc.x() == colX && sc.z() == colZ) {
                minScY = Math.min(minScY, sc.y());
                maxScY = Math.max(maxScY, sc.y());
            }
        }
        if (minScY > maxScY) {
            return false;
        }
        // If bottom of scaffold column still rests directly on ground/floor, mine its bottom 2 blocks from next to it
        // so the worker can step inside (colX, minScY, colZ)!
        SimPos belowMin = new SimPos(colX, minScY - 1, colZ);
        if (world.inBounds(belowMin) && world.hasWalkableFloor(world.getBlock(belowMin))) {
            SimPos bottomSc = new SimPos(colX, minScY, colZ);
            if (!navigateToBreakWithoutNewScaffold(bottomSc) && !navigateToInteractBlock(bottomSc, true)) {
                return false;
            }
            for (int dy = 0; dy <= 1; dy++) {
                SimPos cut = new SimPos(colX, minScY + dy, colZ);
                if (activeScaffolds.remove(cut)) {
                    world.setBlock(cut, SimBlockState.AIR);
                    scaffoldsReclaimed++;
                    if (survivalSupply) {
                        carried.merge("minecraft:dirt", 1, Integer::sum);
                    }
                }
            }
            minScY = Integer.MAX_VALUE;
            maxScY = Integer.MIN_VALUE;
            for (SimPos sc : activeScaffolds) {
                if (sc.x() == colX && sc.z() == colZ) {
                    minScY = Math.min(minScY, sc.y());
                    maxScY = Math.max(maxScY, sc.y());
                }
            }
            if (minScY > maxScY) {
                return true;
            }
        }
        SimPos base = null;
        for (int y = minScY - 1; y >= world.areaMin().y(); y--) {
            SimPos cand = new SimPos(colX, y, colZ);
            if (world.canStand(cand)) {
                base = cand;
                break;
            }
            if (!canScaffoldCell(cand)) {
                return false;
            }
        }
        if (base == null) {
            return false;
        }
        int airGapRise = Math.max(0, (minScY - 2) - base.y());
        if (!ensureScaffoldDirt(airGapRise) || !moveWorkerTo(base)) {
            return false;
        }
        while (npcFeet.y() <= maxScY - 2) {
            for (int clearY = npcFeet.y() + 1; clearY <= Math.min(maxScY, npcFeet.y() + 3); clearY++) {
                SimPos overhead = new SimPos(colX, clearY, colZ);
                if (activeScaffolds.remove(overhead)) {
                    world.setBlock(overhead, SimBlockState.AIR);
                    scaffoldsReclaimed++;
                    if (survivalSupply) {
                        carried.merge("minecraft:dirt", 1, Integer::sum);
                    }
                }
            }
            boolean anyRemainingAbove = false;
            for (int y = npcFeet.y() + 1; y <= maxScY; y++) {
                if (activeScaffolds.contains(new SimPos(colX, y, colZ))) {
                    anyRemainingAbove = true;
                    break;
                }
            }
            if (!anyRemainingAbove) {
                break;
            }
            if (!pillarUpAtCurrentColumn(npcFeet.y() + 1)) {
                break;
            }
        }
        for (int clearY = npcFeet.y() + 1; clearY <= Math.min(maxScY, npcFeet.y() + 4); clearY++) {
            SimPos overhead = new SimPos(colX, clearY, colZ);
            if (activeScaffolds.remove(overhead)) {
                world.setBlock(overhead, SimBlockState.AIR);
                scaffoldsReclaimed++;
                if (survivalSupply) {
                    carried.merge("minecraft:dirt", 1, Integer::sum);
                }
            }
        }
        stepDownFromScaffoldIfStandingOnOne();
        return !activeScaffolds.contains(new SimPos(colX, maxScY, colZ));
    }

    private boolean navigateToBreakWithoutNewScaffold(SimPos targetPos) {
        if (world.canStand(npcFeet)
                && VoxelReach.chooseBreakAim(world, targetPos, npcFeet, true) != null) {
            return true;
        }
        List<SimPos> stances = VoxelReach.candidateStances(world, targetPos, world.standPoint(npcFeet), 2);
        List<SimPos> validStances = new ArrayList<>(stances.size());
        for (SimPos stance : stances) {
            if (VoxelReach.chooseBreakAim(world, targetPos, stance, true) != null) {
                validStances.add(stance);
            }
        }
        return !validStances.isEmpty() && moveWorkerToAny(validStances, targetPos);
    }

    private boolean moveToBreakAndClear(SimPos targetPos) {
        if (!navigateToInteractBlock(targetPos, true)) {
            return false;
        }
        SimBlockState prev = world.getBlock(targetPos);
        world.setBlock(targetPos, SimBlockState.AIR);
        if (prev.isDoubleHigh()) {
            SimPos other = prev.isUpperHalf() ? targetPos.below() : targetPos.above();
            if (world.getBlock(other).id().equals(prev.id())) {
                world.setBlock(other, SimBlockState.AIR);
            }
        }
        return true;
    }

    private boolean navigateToInteractBlock(SimPos targetPos, boolean forbidUnderfoot) {
        if (world.canStand(npcFeet)
                && VoxelReach.chooseBreakAim(world, targetPos, npcFeet, forbidUnderfoot) != null) {
            return true;
        }
        List<SimPos> stances = VoxelReach.candidateStances(world, targetPos, world.standPoint(npcFeet), 2);
        List<SimPos> validStances = new ArrayList<>(stances.size());
        for (SimPos stance : stances) {
            if (VoxelReach.chooseBreakAim(world, targetPos, stance, forbidUnderfoot) != null) {
                validStances.add(stance);
            }
        }
        if (!validStances.isEmpty() && moveWorkerToAny(validStances, targetPos)) {
            return true;
        }
        int maxWorkY = Math.min(world.areaMax().y() + 2, targetPos.y() + 2);
        for (int dx = -VoxelReach.STANCE_RADIUS; dx <= VoxelReach.STANCE_RADIUS; dx++) {
            for (int dz = -VoxelReach.STANCE_RADIUS; dz <= VoxelReach.STANCE_RADIUS; dz++) {
                if ((dx == 0 && dz == 0) || dx * dx + dz * dz > 18) {
                    continue;
                }
                int bx = targetPos.x() + dx;
                int bz = targetPos.z() + dz;
                for (int by = targetPos.y(); by >= world.areaMin().y(); by--) {
                    SimPos base = new SimPos(bx, by, bz);
                    if (!world.canStand(base)) {
                        continue;
                    }
                    for (int workY = by + 1; workY <= maxWorkY; workY++) {
                        if (!canScaffoldCell(new SimPos(bx, workY - 1, bz))) {
                            break;
                        }
                        SimPos topFeet = new SimPos(bx, workY, bz);
                        if (!world.inBounds(topFeet.above()) || !world.isPassable(topFeet)
                                || !world.isPassable(topFeet.above())) {
                            break;
                        }
                        if (aimBreakFromHypotheticalScaffold(topFeet, workY - 1, targetPos, forbidUnderfoot)) {
                            int rise = workY - by;
                            if (ensureScaffoldDirt(rise) && moveWorkerTo(base) && pillarUpAtCurrentColumn(workY)) {
                                return true;
                            }
                            break;
                        }
                    }
                }
            }
        }
        return false;
    }

    private boolean aimBreakFromHypotheticalScaffold(SimPos topFeet, int topDirtY,
                                                     SimPos targetPos, boolean forbidUnderfoot) {
        SimPos dirtPos = new SimPos(topFeet.x(), topDirtY, topFeet.z());
        SimBlockState prev = world.getBlock(dirtPos);
        world.setBlock(dirtPos, SimBlockState.DIRT);
        try {
            return VoxelReach.chooseBreakAim(world, targetPos, topFeet, forbidUnderfoot) != null;
        } finally {
            world.setBlock(dirtPos, prev);
        }
    }

    public boolean verifyAllTargets() {
        if (!activeScaffolds.isEmpty()) {
            return false;
        }
        for (Map.Entry<SimPos, SimBlockState> entry : expectedByWorld.entrySet()) {
            SimBlockState actual = world.getBlock(entry.getKey());
            if (!ConnectedStateMatcher.matches(actual, entry.getValue())) {
                return false;
            }
        }
        return true;
    }

    public boolean verifyPhasesComplete(Set<BuildPhase> phases) {
        for (PhaseClusterScheduler.ScheduledTarget pending : deferredShortageQueue) {
            if (phases.contains(pending.contract().phase())) {
                return false;
            }
        }
        for (int i = cursor; i < activeQueue.size(); i++) {
            if (phases.contains(activeQueue.get(i).contract().phase())) {
                return false;
            }
        }
        return true;
    }

    private SimulationMetrics snapshotMetrics(long startedNanos) {
        long ms = (System.nanoTime() - startedNanos) / 1_000_000L;
        return new SimulationMetrics(
                status,
                pauseReason,
                blockedTarget,
                expectedByWorld.size(),
                placedBlocks,
                clearedBlocks,
                autoMergedCount,
                deferredShortageQueue.size(),
                llmRescueTurns,
                furnitureSwallowedEvents,
                sneakPlacements,
                scaffoldsPlaced,
                scaffoldsReclaimed,
                activeScaffolds.size(),
                supplyTrips,
                Math.round(travelDistance * 100.0) / 100.0,
                ms,
                Map.copyOf(placedByPhase),
                verifyAllTargets()
        );
    }
}
