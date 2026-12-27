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
import java.util.HashMap;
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
    private static final int FETCH_LOOKAHEAD_STEPS = 1400;
    private static final int MAX_ITEM_PER_TRIP = 640;
    private static final int TRIP_ITEMS_LIMIT = 1792;
    private static final int NEXT_PHASE_PRELOAD_ITEMS = 192;
    private static final int BACKPACK_TOTAL_SLOTS = 36;
    private static final int RESERVED_UTILITY_SLOTS = 4;
    private static final int CHEST_SLOTS = 27;
    private static final int MAX_STACK_SIZE = 64;
    private static final int CHAMBER_ESCAPE_CAPACITY = 4096;
    private static final int SCAFFOLD_FETCH_BATCH = 64;
    private static final int DESCENT_DIRT_RESERVE = 4;
    private static final int CLUSTER_LOOKAHEAD = 192;
    private static final int LOCAL_FIELD_RADIUS = 14;
    private static final int LOCAL_FIELD_MAX_STEPS = 36;
    private static final int LOCAL_FIELD_MAX_EXPANDED = 1024;
    private static final int GEODESIC_STANCE_SAMPLE_LIMIT = 12;
    private static final int CO_REACH_LOOKAHEAD = 24;
    private static final double CO_REACH_BONUS_PER_TARGET = 0.80;
    private static final double CO_REACH_MAX_DETOUR = 1.25;
    private static final int NEARBY_GEODESIC_SWAP_LOOKAHEAD = 128;
    private static final double NEARBY_GEODESIC_TRIGGER_COST = 3.5;
    private static final int SAFE_LEDGE_DROP = 6;
    private static final int ROOF_ESCAPE_SAFE_DROP = 5;
    public static final String RECLOSE_CLUSTER_ID = "__reclose_access__";

    private static boolean isRecloseStep(PhaseClusterScheduler.ScheduledTarget step) {
        if (step == null || step.contract() == null) {
            return false;
        }
        String cid = step.contract().clusterId();
        return RECLOSE_CLUSTER_ID.equals(cid) || "reclose".equals(cid);
    }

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
    private final Set<SimPos> pendingPositions = new HashSet<>();
    private final List<PhaseClusterScheduler.ScheduledTarget> deferredShortageQueue = new ArrayList<>();
    private final Set<SimPos> deferredShortageSet = new HashSet<>();
    private final Map<String, Integer> carried = new LinkedHashMap<>();
    private final Set<SimPos> activeScaffolds = new HashSet<>();
    private final List<SimPos> clearanceOrder = new ArrayList<>();
    private boolean reopeningAccess;
    private final Map<BuildPhase, Integer> placedByPhase = new EnumMap<>(BuildPhase.class);
    private final SimPos[] chamberQueue = new SimPos[CHAMBER_ESCAPE_CAPACITY];
    private final int[] chamberParent = new int[CHAMBER_ESCAPE_CAPACITY];
    private final Set<Long> chamberVisited = new HashSet<>(1024);
    private final Set<Long> cachedEscapeAirCells = new HashSet<>(512);
    private SimPos cachedSafeFeet = null;
    private int cachedSafeDirt = -1;
    private int cachedScaffoldsReclaimed = -1;
    private long worldEpoch = 1L;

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
    private boolean fetchingScaffoldDirt = false;
    private final boolean survivalSupply;
    private final SimPos planOrigin;
    private final int planRotation;
    private final boolean replicaBlueprint;

    public CpuConstructionSimulator(InMemoryVoxelWorld world,
                                    List<PhaseClusterScheduler.ScheduledTarget> scheduledTargets,
                                    Set<SimPos> explicitExcavation,
                                    boolean survivalSupply) {
        this(world, scheduledTargets, explicitExcavation, survivalSupply, world.origin(), 0, false);
    }

    public CpuConstructionSimulator(InMemoryVoxelWorld world,
                                    List<PhaseClusterScheduler.ScheduledTarget> scheduledTargets,
                                    Set<SimPos> explicitExcavation,
                                    boolean survivalSupply,
                                    SimPos planOrigin,
                                    int planRotation) {
        this(world, scheduledTargets, explicitExcavation, survivalSupply, planOrigin, planRotation, false);
    }

    public CpuConstructionSimulator(InMemoryVoxelWorld world,
                                    List<PhaseClusterScheduler.ScheduledTarget> scheduledTargets,
                                    Set<SimPos> explicitExcavation,
                                    boolean survivalSupply,
                                    SimPos planOrigin,
                                    int planRotation,
                                    boolean replicaBlueprint) {
        this.world = world;
        this.survivalSupply = survivalSupply;
        this.planOrigin = planOrigin;
        this.planRotation = planRotation;
        this.replicaBlueprint = replicaBlueprint;
        this.npcFeet = world.spawn();
        for (BuildPhase p : BuildPhase.values()) {
            placedByPhase.put(p, 0);
        }
        for (PhaseClusterScheduler.ScheduledTarget t : scheduledTargets) {
            designCells.add(t.world());
            expectedByWorld.put(t.world(), t.state());
            activeQueue.add(t);
            if (!isRecloseStep(t)) {
                pendingPositions.add(t.world());
            }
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

        boolean replicaBlueprint = blueprint.has("source_project")
                && !blueprint.get("source_project").isJsonNull()
                && !blueprint.get("source_project").getAsString().isBlank();
        Map<SimPos, SimBlockState> originalStates = new LinkedHashMap<>(rawTargets.size() * 2);
        Map<SimPos, BuildPhase> originalExplicitPhases = new LinkedHashMap<>(rawTargets.size() * 2);
        List<PhaseClusterScheduler.SimTarget> schedulerInputs = new ArrayList<>(rawTargets.size());
        for (PhaseClusterScheduler.SimTarget t : rawTargets) {
            originalStates.put(t.world(), t.state());
            if (t.hasExplicitContract() && t.explicitContract() != null) {
                originalExplicitPhases.put(t.world(), t.explicitContract().phase());
            }
            SimBlockState schedState = nativePlacementStateFor(t.state(), replicaBlueprint);
            schedulerInputs.add(schedState == t.state()
                    ? t
                    : new PhaseClusterScheduler.SimTarget(
                            t.index(), t.local(), t.world(), schedState, t.explicitContract(), t.hasExplicitContract()
                    ));
        }

        Set<SimPos> clearingSet = preClear.toClear().keySet();
        java.util.function.Predicate<SimPos> terrainSupportPred = pos -> {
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
        };
        List<PhaseClusterScheduler.ScheduledTarget> rawScheduled = mode == ScheduleMode.LEGACY_Y_LAYER
                ? PhaseClusterScheduler.legacyOrder(schedulerInputs)
                : PhaseClusterScheduler.schedule(schedulerInputs, foundation, landings, terrainSupportPred);
        List<PhaseClusterScheduler.ScheduledTarget> scheduled = restoreStatesAndRebucketOrphanedCupolaFurnishings(
                rawScheduled, originalStates, originalExplicitPhases, mode, terrainSupportPred
        );

        return new CpuConstructionSimulator(
                world, scheduled, excavation, inventorySnapshot != null, origin, rotation, replicaBlueprint
        );
    }

    private static List<PhaseClusterScheduler.ScheduledTarget> restoreStatesAndRebucketOrphanedCupolaFurnishings(
            List<PhaseClusterScheduler.ScheduledTarget> rawScheduled,
            Map<SimPos, SimBlockState> originalStates,
            Map<SimPos, BuildPhase> originalExplicitPhases,
            ScheduleMode mode,
            java.util.function.Predicate<SimPos> terrainSupportPred) {
        List<PhaseClusterScheduler.ScheduledTarget> restored = new ArrayList<>(rawScheduled.size());
        Map<SimPos, BuildPhase> phaseByPos = new LinkedHashMap<>(rawScheduled.size() * 2);
        for (PhaseClusterScheduler.ScheduledTarget st : rawScheduled) {
            SimBlockState orig = originalStates.getOrDefault(st.world(), st.state());
            PhaseClusterScheduler.ScheduledTarget item = orig == st.state()
                    ? st
                    : new PhaseClusterScheduler.ScheduledTarget(st.originalIndex(), st.local(), st.world(), orig, st.contract());
            restored.add(item);
            phaseByPos.put(item.world(), item.contract().phase());
        }
        if (mode == ScheduleMode.LEGACY_Y_LAYER) {
            return restored;
        }
        // If crawlspace promotion lifted roof-mounted furnishings (e.g. open cupola trapdoors) into STRUCTURE
        // after promoteRoofMountedStructures ran, they form an ungrounded island disconnected from terrain
        // without ROOF. Demote ungrounded STRUCTURE blocks back to FURNISHING (if originally furnishing/trapdoor)
        // or ROOF so their cupola roof supports are built first.
        Set<SimPos> groundedEarly = new HashSet<>(restored.size() * 2);
        java.util.ArrayDeque<SimPos> bfs = new java.util.ArrayDeque<>();
        for (PhaseClusterScheduler.ScheduledTarget st : restored) {
            BuildPhase p = st.contract().phase();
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
                if ((np == BuildPhase.FOUNDATION_STAIRS || np == BuildPhase.STRUCTURE) && groundedEarly.add(nb)) {
                    bfs.addLast(nb);
                }
            }
        }

        List<PhaseClusterScheduler.ScheduledTarget> demotedToRoof = new ArrayList<>();
        List<PhaseClusterScheduler.ScheduledTarget> demotedToFurnishing = new ArrayList<>();
        List<PhaseClusterScheduler.ScheduledTarget> kept = new ArrayList<>(restored.size());
        for (PhaseClusterScheduler.ScheduledTarget st : restored) {
            if (st.contract().phase() == BuildPhase.STRUCTURE && !groundedEarly.contains(st.world())) {
                boolean toFurnishing = st.state().isTrapdoor()
                        || originalExplicitPhases.get(st.world()) == BuildPhase.FURNISHING;
                BuildPhase targetPhase = toFurnishing ? BuildPhase.FURNISHING : BuildPhase.ROOF;
                StepContract updated = new StepContract(
                        targetPhase,
                        st.contract().clusterId() != null ? st.contract().clusterId() : "cupola_deferred",
                        st.contract().deferOnShortage()
                );
                PhaseClusterScheduler.ScheduledTarget moved = new PhaseClusterScheduler.ScheduledTarget(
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
        List<PhaseClusterScheduler.ScheduledTarget> combined = restored;
        if (!demotedToRoof.isEmpty() || !demotedToFurnishing.isEmpty()) {
            Comparator<PhaseClusterScheduler.ScheduledTarget> byPos = Comparator
                    .comparingInt((PhaseClusterScheduler.ScheduledTarget t) -> t.world().y())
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
                // Place stacked cupola open-trapdoors top-down so lower open trapdoors never occlude upward LOS.
                demotedToFurnishing.sort(Comparator
                        .comparingInt((PhaseClusterScheduler.ScheduledTarget t) -> t.world().y()).reversed()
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
        return ensureTopDownStackedOpenTrapdoors(
                ensureWithinPhaseNeighborSupportOrder(combined, terrainSupportPred)
        );
    }

    /**
     * For stacked {@code open=true} trapdoors (e.g. vertical lantern-cupola lattice screens) within the same
     * {@link BuildPhase}, ensure the upper trapdoor is placed before the lower trapdoor directly beneath it so
     * the lower open trapdoor's vertical hinge blade never occludes upward placement rays.
     */
    private static List<PhaseClusterScheduler.ScheduledTarget> ensureTopDownStackedOpenTrapdoors(
            List<PhaseClusterScheduler.ScheduledTarget> scheduled) {
        List<PhaseClusterScheduler.ScheduledTarget> out = new ArrayList<>(scheduled);
        boolean changed = true;
        int guard = 0;
        while (changed && guard++ < 8) {
            changed = false;
            Map<SimPos, Integer> openTrapdoorIdx = new HashMap<>();
            for (int i = 0; i < out.size(); i++) {
                PhaseClusterScheduler.ScheduledTarget st = out.get(i);
                if (st.state().isTrapdoor() && "true".equals(st.state().properties().get("open"))) {
                    openTrapdoorIdx.put(st.world(), i);
                }
            }
            for (int i = 0; i < out.size(); i++) {
                PhaseClusterScheduler.ScheduledTarget lower = out.get(i);
                if (!lower.state().isTrapdoor() || !"true".equals(lower.state().properties().get("open"))) {
                    continue;
                }
                Integer upperIdx = openTrapdoorIdx.get(lower.world().above());
                if (upperIdx != null && upperIdx > i
                        && out.get(upperIdx).contract().phase() == lower.contract().phase()) {
                    PhaseClusterScheduler.ScheduledTarget upper = out.remove((int) upperIdx);
                    out.add(i, upper);
                    changed = true;
                    break;
                }
            }
        }
        return out;
    }

    /**
     * Preserves the scheduled order within each {@link BuildPhase} whenever a target already has at least one
     * terrain-grounded or previously scheduled 6-neighbor, while deferring downward-hanging pendants (e.g. cupola
     * lantern stems hanging from an upper roof cap) behind the upper neighbor that supports them.
     */
    private static List<PhaseClusterScheduler.ScheduledTarget> ensureWithinPhaseNeighborSupportOrder(
            List<PhaseClusterScheduler.ScheduledTarget> scheduled,
            java.util.function.Predicate<SimPos> terrainSupportPred) {
        List<PhaseClusterScheduler.ScheduledTarget> out = new ArrayList<>(scheduled.size());
        Set<SimPos> placed = new HashSet<>(scheduled.size() * 2);
        int idx = 0;
        while (idx < scheduled.size()) {
            BuildPhase phase = scheduled.get(idx).contract().phase();
            int end = idx;
            while (end < scheduled.size() && scheduled.get(end).contract().phase() == phase) {
                end++;
            }
            List<PhaseClusterScheduler.ScheduledTarget> deferred = new ArrayList<>();
            for (int i = idx; i < end; i++) {
                PhaseClusterScheduler.ScheduledTarget st = scheduled.get(i);
                if (st.state().isUpperHalf()
                        || hasOrientableScheduledOrTerrainNeighbor(st.world(), st.state(), placed, terrainSupportPred)) {
                    out.add(st);
                    placed.add(st.world());
                    drainNewlySupported(deferred, out, placed, terrainSupportPred, true);
                } else {
                    deferred.add(st);
                }
            }
            drainNewlySupported(deferred, out, placed, terrainSupportPred, true);
            while (!deferred.isEmpty()) {
                // Release a single lowest-Y block that has a non-axis 6-neighbor (which can use a temporary click anchor),
                // then immediately resume strict orientable draining so logs/pillars attach to real UP/DOWN faces first.
                int bestIdx = -1;
                int bestY = Integer.MAX_VALUE;
                for (int i = 0; i < deferred.size(); i++) {
                    PhaseClusterScheduler.ScheduledTarget cand = deferred.get(i);
                    if (hasScheduledOrTerrainNeighbor(cand.world(), placed, terrainSupportPred)
                            && cand.world().y() < bestY) {
                        bestY = cand.world().y();
                        bestIdx = i;
                    }
                }
                if (bestIdx < 0) {
                    break;
                }
                PhaseClusterScheduler.ScheduledTarget seed = deferred.remove(bestIdx);
                out.add(seed);
                placed.add(seed.world());
                drainNewlySupported(deferred, out, placed, terrainSupportPred, true);
            }
            // Append any remaining items in original relative order if supported only across phases.
            for (PhaseClusterScheduler.ScheduledTarget rem : deferred) {
                out.add(rem);
                placed.add(rem.world());
            }
            idx = end;
        }
        return out;
    }

    private static void drainNewlySupported(List<PhaseClusterScheduler.ScheduledTarget> deferred,
                                            List<PhaseClusterScheduler.ScheduledTarget> out,
                                            Set<SimPos> placed,
                                            java.util.function.Predicate<SimPos> terrainSupportPred,
                                            boolean requireAxisOrientation) {
        boolean progress = !deferred.isEmpty();
        while (progress) {
            progress = false;
            for (int i = deferred.size() - 1; i >= 0; i--) {
                PhaseClusterScheduler.ScheduledTarget cand = deferred.get(i);
                boolean ready = requireAxisOrientation
                        ? hasOrientableScheduledOrTerrainNeighbor(cand.world(), cand.state(), placed, terrainSupportPred)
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
            java.util.function.Predicate<SimPos> terrainSupportPred) {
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
                                                         java.util.function.Predicate<SimPos> terrainSupportPred) {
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

        // Inspect any newly added V2 target cells or new excavation cells for auto-mergeable ground cover vs obstacles.
        VoxelWorldView nonOwnedWorld = new VoxelWorldView() {
            @Override
            public boolean inBounds(SimPos pos) {
                return world.inBounds(pos);
            }

            @Override
            public boolean canTravelAt(SimPos pos) {
                return world.canTravelAt(pos);
            }

            @Override
            public boolean canBuildAt(SimPos pos) {
                return world.canBuildAt(pos);
            }

            @Override
            public SimBlockState getBlock(SimPos pos) {
                if (activeScaffolds.contains(pos) || expectedByWorld.containsKey(pos) || pendingClearSet.contains(pos)) {
                    return SimBlockState.AIR;
                }
                return world.getBlock(pos);
            }

            @Override
            public boolean isProtectedFacility(SimPos pos) {
                return world.isProtectedFacility(pos);
            }
        };
        SimPhysics.ClearancePlan revClear = SimPhysics.planClearance(nonOwnedWorld, newPlannedMap, excavation);
        if (!revClear.obstacles().isEmpty()) {
            Map.Entry<SimPos, String> first = revClear.obstacles().entrySet().iterator().next();
            throw new IllegalStateException("Hot-revision clearance obstacle at " + first.getKey() + ": " + first.getValue());
        }
        pendingClearSet.addAll(revClear.toClear().keySet());
        this.autoMergedCount += revClear.autoMergedCover().size();

        Set<SimPos> removedOwnedSet = new HashSet<>();
        for (SimPos oldPos : expectedByWorld.keySet()) {
            if (!newPlannedMap.containsKey(oldPos)) {
                removedOwnedSet.add(oldPos);
            }
        }
        pendingClearSet.addAll(removedOwnedSet);

        Map<SimPos, String> supportIssues = SimPhysics.checkStructuralSupport(
                newPlannedMap,
                pendingClearSet,
                (neighborPos, faceTowardTarget) -> world.inBounds(neighborPos)
                        && !activeScaffolds.contains(neighborPos)
                        && !removedOwnedSet.contains(neighborPos)
                        && world.getBlock(neighborPos).isFaceSturdy(faceTowardTarget),
                SimPhysics.DEFAULT_MAX_CANTILEVER_SPAN
        );
        if (!supportIssues.isEmpty()) {
            Map.Entry<SimPos, String> first = supportIssues.entrySet().iterator().next();
            throw new IllegalStateException("Hot-revision structural support failure at " + first.getKey() + ": " + first.getValue());
        }

        Map<SimPos, SimBlockState> originalStates = new LinkedHashMap<>(rawTargets.size() * 2);
        Map<SimPos, BuildPhase> originalExplicitPhases = new LinkedHashMap<>(rawTargets.size() * 2);
        List<PhaseClusterScheduler.SimTarget> schedulerInputs = new ArrayList<>(rawTargets.size());
        for (PhaseClusterScheduler.SimTarget t : rawTargets) {
            originalStates.put(t.world(), t.state());
            if (t.hasExplicitContract() && t.explicitContract() != null) {
                originalExplicitPhases.put(t.world(), t.explicitContract().phase());
            }
            SimBlockState schedState = nativePlacementStateFor(t.state(), this.replicaBlueprint);
            schedulerInputs.add(schedState == t.state()
                    ? t
                    : new PhaseClusterScheduler.SimTarget(
                            t.index(), t.local(), t.world(), schedState, t.explicitContract(), t.hasExplicitContract()
                    ));
        }
        java.util.function.Predicate<SimPos> terrainSupportPred = pos -> {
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
        };
        List<PhaseClusterScheduler.ScheduledTarget> rawScheduled = mode == ScheduleMode.LEGACY_Y_LAYER
                ? PhaseClusterScheduler.legacyOrder(schedulerInputs)
                : PhaseClusterScheduler.schedule(schedulerInputs, foundation, landings, terrainSupportPred);
        List<PhaseClusterScheduler.ScheduledTarget> scheduled = restoreStatesAndRebucketOrphanedCupolaFurnishings(
                rawScheduled, originalStates, originalExplicitPhases, mode, terrainSupportPred
        );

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
        for (SimPos covPos : revClear.toClear().keySet()) {
            if (!activeScaffolds.contains(covPos) && !world.getBlock(covPos).isAir()
                    && !remainingClearance.contains(covPos)) {
                remainingClearance.add(covPos);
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
        this.pendingPositions.clear();
        for (PhaseClusterScheduler.ScheduledTarget st : nextQueue) {
            if (!isRecloseStep(st)) {
                this.pendingPositions.add(st.world());
            }
        }
        this.cursor = 0;
        this.deferredShortageQueue.clear();
        this.deferredShortageSet.clear();
        this.placedBlocks = keptCount;
        this.cachedSafeFeet = null;
        this.cachedEscapeAirCells.clear();
        this.worldEpoch++;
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
        worldEpoch++;
    }

    private void setWorldBlock(SimPos pos, SimBlockState state) {
        world.setBlock(pos, state);
        worldEpoch++;
    }

    private static boolean isHandToggleableTrapdoor(SimBlockState state) {
        return state != null
                && state.isTrapdoor()
                && !"minecraft:iron_trapdoor".equals(state.id())
                && !"true".equals(state.properties().get("powered"));
    }

    private static SimBlockState nativePlacementStateFor(SimBlockState desired, boolean replica) {
        if (desired != null && desired.isTrapdoor() && "true".equals(desired.properties().get("open"))
                && (replica || isHandToggleableTrapdoor(desired))) {
            Map<String, String> closed = new LinkedHashMap<>(desired.properties());
            closed.put("open", "false");
            return SimBlockState.of(desired.id(), closed);
        }
        return desired;
    }

    private SimBlockState nativePlacementState(SimBlockState desired) {
        return nativePlacementStateFor(desired, this.replicaBlueprint);
    }

    private VoxelReach.AimHit choosePlacementAim(VoxelWorldView view,
                                                 SimPos targetPos,
                                                 SimBlockState desired,
                                                 boolean replica,
                                                 SimPos stanceFeet) {
        return VoxelReach.choosePlacementAim(view, targetPos, nativePlacementState(desired), replica, stanceFeet);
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
        boolean cleanedScaffoldsInWindow = false;
        BuildPhase currentPhase = cursor < activeQueue.size() ? activeQueue.get(cursor).contract().phase() : null;
        while (cursor < activeQueue.size()) {
            if (clearedBlocks + placedBlocks >= maxProcessedSteps) {
                status = "PAUSED";
                pauseReason = "paused_by_request";
                return snapshotMetrics(t0);
            }
            if (activeScaffolds.size() >= 24 && !activeScaffolds.contains(npcFeet.below())
                    && npcFeet.y() <= world.spawn().y() + 3) {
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
            if (!step.state().isPassable() && !activeScaffolds.isEmpty()) {
                if (reclaimScaffoldsThreatenedByPlacement(step)) {
                    preverifiedAim = null;
                }
            }

            SimBlockState actual = world.getBlock(step.world());
            if (ConnectedStateMatcher.matchesInstalledDoor(actual, step.state())) {
                pendingPositions.remove(step.world());
                cursor++;
                consecutiveDeferrals = 0;
                continue;
            }

            String neededItem = step.state().primaryItemId();
            int neededUnits = step.state().itemUnits();
            String neededPotPlant = step.state().pottedPlantItemId();
            if (survivalSupply && neededItem != null && neededUnits > 0) {
                boolean missingPrimary = carried.getOrDefault(neededItem, 0) < neededUnits;
                boolean missingPotPlant = neededPotPlant != null && carried.getOrDefault(neededPotPlant, 0) < 1;
                if (missingPrimary || missingPotPlant) {
                    preverifiedAim = null;
                    boolean fetchedPrimary = !missingPrimary || fetchSupplyFor(cursor, neededItem, neededUnits);
                    boolean fetchedPlant = !missingPotPlant || (fetchedPrimary && fetchSupplyFor(cursor, neededPotPlant, 1));
                    if (!fetchedPrimary || !fetchedPlant) {
                        if (step.contract().deferOnShortage()) {
                            deferShortageStepAtCursor();
                            consecutiveDeferrals = 0;
                            continue;
                        }
                        cleanAllScaffolds();
                        status = "PAUSED";
                        pauseReason = "awaiting_materials";
                        String shortItem = !fetchedPrimary ? neededItem : neededPotPlant;
                        blockedTarget = step.local() + " world=" + step.world() + " item=" + shortItem + " npc=" + npcFeet;
                        return snapshotMetrics(t0);
                    }
                }
            }

            boolean placed = (preverifiedAim != null && commitPlacement(step, preverifiedAim))
                    || attemptEmbodiedPlacement(step);
            if (!placed) {
                int rotWindow = countRotationWindow(cursor);
                if (consecutiveDeferrals < rotWindow && rotWindow > 1 && rotateStepWithinPhase(cursor)) {
                    consecutiveDeferrals++;
                    continue;
                }
                if (!cleanedScaffoldsInWindow && !activeScaffolds.isEmpty()) {
                    cleanAllScaffolds();
                    cleanedScaffoldsInWindow = true;
                    consecutiveDeferrals = 0;
                    continue;
                }
                if (attemptBoundedAccessReopen(step, this.replicaBlueprint)) {
                    consecutiveDeferrals = 0;
                    cleanedScaffoldsInWindow = false;
                    cursor++;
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
            cleanedScaffoldsInWindow = false;
            cursor++;
        }

        cleanAllScaffolds();

        if (!deferredShortageQueue.isEmpty()) {
            status = "PAUSED";
            pauseReason = "awaiting_materials";
            return snapshotMetrics(t0);
        }

        closeHandOpenedDoors();
        String mismatch = firstVerificationMismatch();
        status = mismatch == null ? "COMPLETED" : "FAILED";
        pauseReason = mismatch == null ? null : "world_verification_failed";
        blockedTarget = mismatch;
        return snapshotMetrics(t0);
    }

    private void closeHandOpenedDoors() {
        List<SimPos> openLowers = new ArrayList<>();
        for (Map.Entry<SimPos, SimBlockState> entry : expectedByWorld.entrySet()) {
            SimPos pos = entry.getKey();
            SimBlockState expected = entry.getValue();
            if (expected.isUpperHalf()) {
                continue;
            }
            SimBlockState actual = world.getBlock(pos);
            if (!ConnectedStateMatcher.matches(actual, expected)
                    && ConnectedStateMatcher.matchesInstalledDoor(actual, expected)) {
                openLowers.add(pos);
            }
        }
        for (SimPos doorLower : openLowers) {
            SimBlockState expectedLower = expectedByWorld.get(doorLower);
            SimBlockState actualLower = world.getBlock(doorLower);
            if (expectedLower == null || ConnectedStateMatcher.matches(actualLower, expectedLower)) {
                continue;
            }
            List<SimPos> closeStances = new ArrayList<>();
            for (SimPos stance : VoxelReach.candidateStances(world, doorLower, world.standPoint(npcFeet), 2)) {
                if (!stance.equals(doorLower)
                        && !VoxelReach.intersectsActorAt(world, stance, doorLower)
                        && !VoxelReach.intersectsActorAt(world, stance, doorLower.above())
                        && VoxelReach.chooseBreakAim(world, doorLower, stance, true) != null) {
                    closeStances.add(stance);
                }
            }
            boolean canCloseNow = !npcFeet.equals(doorLower)
                    && !VoxelReach.intersectsActorAt(world, npcFeet, doorLower)
                    && !VoxelReach.intersectsActorAt(world, npcFeet, doorLower.above())
                    && world.canStand(npcFeet)
                    && VoxelReach.chooseBreakAim(world, doorLower, npcFeet, true) != null;
            if (!canCloseNow && !closeStances.isEmpty()) {
                canCloseNow = moveWorkerToAny(closeStances, doorLower)
                        && VoxelReach.chooseBreakAim(world, doorLower, npcFeet, true) != null;
            }
            if (canCloseNow) {
                setWorldBlock(doorLower, expectedLower);
                SimPos doorUpper = doorLower.above();
                SimBlockState expectedUpper = expectedByWorld.get(doorUpper);
                if (expectedUpper != null && ConnectedStateMatcher.matchesInstalledDoor(world.getBlock(doorUpper), expectedUpper)) {
                    setWorldBlock(doorUpper, expectedUpper);
                }
            }
        }
    }

    public SimulationMetrics resumeUntilComplete() {
        if (!deferredShortageQueue.isEmpty()) {
            for (PhaseClusterScheduler.ScheduledTarget st : deferredShortageQueue) {
                if (!isRecloseStep(st)) {
                    pendingPositions.add(st.world());
                }
            }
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

    private boolean hasCarriedInventoryFor(PhaseClusterScheduler.ScheduledTarget step) {
        if (!survivalSupply) {
            return true;
        }
        String item = step.state().primaryItemId();
        if (item != null && step.state().itemUnits() > 0
                && carried.getOrDefault(item, 0) < step.state().itemUnits()) {
            return false;
        }
        String potPlant = step.state().pottedPlantItemId();
        return potPlant == null || carried.getOrDefault(potPlant, 0) >= 1;
    }

    private static boolean withinSafeDrainYWindow(PhaseClusterScheduler.ScheduledTarget head,
                                                  PhaseClusterScheduler.ScheduledTarget cand,
                                                  boolean sameStanceDrain) {
        int baseY = head.world().y();
        int candY = cand.world().y();
        return switch (head.contract().phase()) {
            case ROOF -> sameStanceDrain ? (candY <= baseY + 2) : (candY <= baseY);
            case FURNISHING -> Math.abs(candY - baseY) <= 3;
            case FOUNDATION_STAIRS, STRUCTURE -> candY <= baseY + (sameStanceDrain ? 3 : 2);
        };
    }

    private VoxelReach.AimHit opportunisticClusterSwap() {
        if (cursor >= activeQueue.size()) {
            return null;
        }
        PhaseClusterScheduler.ScheduledTarget head = activeQueue.get(cursor);
        if (head.state().isUpperHalf()) {
            return null;
        }
        boolean headHasMaterials = hasCarriedInventoryFor(head);
        VoxelReach.AimHit headAim = headHasMaterials ? aimFromCurrentStance(head) : null;
        if (headAim != null || head.contract().clusterId() == null || isRecloseStep(head)) {
            return headAim;
        }
        if (!world.canStand(npcFeet)) {
            return null;
        }
        BuildPhase phase = head.contract().phase();
        String headCluster = head.contract().clusterId();
        int limit = Math.min(activeQueue.size(), cursor + CLUSTER_LOOKAHEAD);
        int firstCrossClusterIdx = -1;
        VoxelReach.AimHit firstCrossClusterAim = null;

        // Drain the 4.5m co-reachable sphere from the current stance across 5x4x5 cluster seams
        // within the same BuildPhase and safe Y window (preferring same-cluster targets first).
        for (int i = cursor + 1; i < limit; i++) {
            PhaseClusterScheduler.ScheduledTarget cand = activeQueue.get(i);
            if (cand.contract().phase() != phase || isRecloseStep(cand)) {
                break;
            }
            if (!withinSafeDrainYWindow(head, cand, true)) {
                continue;
            }
            if (cand.state().isUpperHalf() || cand.state().isPairedLower()
                    || activeScaffolds.contains(cand.world())) {
                continue;
            }
            SimPos cw = cand.world();
            if (Math.abs(cw.x() - npcFeet.x()) > 5
                    || Math.abs(cw.z() - npcFeet.z()) > 5
                    || Math.abs(cw.y() - (npcFeet.y() + 1)) > 5) {
                continue;
            }
            boolean sameCluster = headCluster.equals(cand.contract().clusterId());
            if (!sameCluster && firstCrossClusterIdx >= 0) {
                continue;
            }
            if (!hasCarriedInventoryFor(cand)) {
                continue;
            }
            if (wouldSealOrBuryUnplacedNeighbor(cw, cand.state(), true)) {
                continue;
            }
            VoxelReach.AimHit candAim = aimFromCurrentStance(cand);
            if (candAim != null) {
                if (sameCluster) {
                    activeQueue.remove(i);
                    activeQueue.add(cursor, cand);
                    return candAim;
                }
                firstCrossClusterIdx = i;
                firstCrossClusterAim = candAim;
            }
        }
        if (firstCrossClusterIdx >= 0) {
            PhaseClusterScheduler.ScheduledTarget chosen = activeQueue.remove(firstCrossClusterIdx);
            activeQueue.add(cursor, chosen);
            return firstCrossClusterAim;
        }
        return null;
    }

    private boolean wouldSealOrBuryUnplacedNeighbor(SimPos candPos, SimBlockState candState, boolean forbidBelow) {
        boolean isFurnishing = cursor < activeQueue.size()
                && activeQueue.get(cursor).contract().phase() == BuildPhase.FURNISHING;
        return wouldSealOrBuryUnplacedNeighbor(candPos, candState, forbidBelow, isFurnishing);
    }

    private boolean wouldSealOrBuryUnplacedNeighbor(SimPos candPos, SimBlockState candState,
                                                    boolean forbidBelow, boolean forbidAdjacentFurnishing) {
        if (candState != null && candState.isTrapdoor() && "true".equals(candState.properties().get("open"))) {
            SimPos above = candPos.above();
            SimBlockState aboveExp = expectedByWorld.get(above);
            if (pendingPositions.contains(above) && aboveExp != null
                    && aboveExp.isTrapdoor() && "true".equals(aboveExp.properties().get("open"))) {
                return true;
            }
        }
        return SimConstructionSafety.wouldSealOrBuryUnplacedNeighbor(
                world,
                candPos,
                candState,
                pos -> !pos.equals(candPos) && pendingPositions.contains(pos),
                forbidBelow,
                forbidAdjacentFurnishing
        );
    }

    private boolean isSoleStepBeforeReclose(PhaseClusterScheduler.ScheduledTarget step) {
        return cursor + 1 < activeQueue.size()
                && activeQueue.get(cursor) == step
                && isRecloseStep(activeQueue.get(cursor + 1));
    }

    private VoxelReach.AimHit aimFromCurrentStance(PhaseClusterScheduler.ScheduledTarget step) {
        double dx = (npcFeet.x() + 0.5) - (step.world().x() + 0.5);
        double dy = (npcFeet.y() + VoxelReach.EYE_HEIGHT) - (step.world().y() + 0.5);
        double dz = (npcFeet.z() + 0.5) - (step.world().z() + 0.5);
        if (dx * dx + dy * dy + dz * dz > 38.0) {
            return null;
        }
        if (!world.canStand(npcFeet) || !world.getBlock(step.world()).isAir()
                || (!isRecloseStep(step) && !isSoleStepBeforeReclose(step)
                    && wouldSealOrBuryUnplacedNeighbor(step.world(), step.state(), false))) {
            return null;
        }
        VoxelReach.AimHit aim = choosePlacementAim(world, step.world(), step.state(), this.replicaBlueprint, npcFeet);
        if (aim != null && !wouldTrapWorkerInChamber(npcFeet, step.world(), step.state())) {
            return aim;
        }
        return null;
    }

    private void deferShortageStepAtCursor() {
        PhaseClusterScheduler.ScheduledTarget step = activeQueue.remove(cursor);
        deferredShortageQueue.add(step);
        deferredShortageSet.add(step.world());
        pendingPositions.remove(step.world());
        if (step.state().isPairedLower() && cursor < activeQueue.size()) {
            PhaseClusterScheduler.ScheduledTarget next = activeQueue.get(cursor);
            if (next.world().equals(step.world().above()) && next.state().isUpperHalf()) {
                PhaseClusterScheduler.ScheduledTarget upper = activeQueue.remove(cursor);
                deferredShortageQueue.add(upper);
                deferredShortageSet.add(upper.world());
                pendingPositions.remove(upper.world());
            }
        }
    }

    private boolean inRotationWindow(PhaseClusterScheduler.ScheduledTarget step,
                                     PhaseClusterScheduler.ScheduledTarget cand) {
        BuildPhase phase = step.contract().phase();
        if (cand.contract().phase() != phase || isRecloseStep(step) || isRecloseStep(cand)) {
            return false;
        }
        if (step.contract().clusterId() == null) {
            return cand.world().y() <= step.world().y() + 1;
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

    private boolean hasCurrentNonScaffoldSupport(SimPos pos) {
        for (SimFace face : SimFace.values()) {
            SimPos nb = pos.relative(face);
            if (activeScaffolds.contains(nb) || !world.inBounds(nb)) {
                continue;
            }
            if (world.getBlock(nb).canClickForSupport()) {
                return true;
            }
        }
        return false;
    }

    private boolean rotateStepWithinPhase(int idx) {
        PhaseClusterScheduler.ScheduledTarget step = activeQueue.get(idx);
        int insertAt = idx + 1;
        while (insertAt < activeQueue.size() && inRotationWindow(step, activeQueue.get(insertAt))) {
            insertAt++;
        }
        if (insertAt <= idx + 1) {
            return false;
        }
        boolean paired = step.state().isPairedLower() && idx + 1 < insertAt
                && activeQueue.get(idx + 1).world().equals(step.world().above());
        boolean topHungPendant = !hasCurrentNonScaffoldSupport(step.world())
                && expectedByWorld.containsKey(step.world().above())
                && world.getBlock(step.world().above()).isAir();

        List<PhaseClusterScheduler.ScheduledTarget> early = new ArrayList<>(insertAt - idx);
        List<PhaseClusterScheduler.ScheduledTarget> delayed = new ArrayList<>(2);
        List<PhaseClusterScheduler.ScheduledTarget> sameColumnAbove = new ArrayList<>();
        delayed.add(step);
        int startScan = idx + 1;
        if (paired) {
            delayed.add(activeQueue.get(idx + 1));
            startScan = idx + 2;
        }
        for (int i = startScan; i < insertAt; i++) {
            PhaseClusterScheduler.ScheduledTarget cand = activeQueue.get(i);
            if (!topHungPendant
                    && cand.world().x() == step.world().x()
                    && cand.world().z() == step.world().z()
                    && cand.world().y() > step.world().y()) {
                sameColumnAbove.add(cand);
            } else {
                early.add(cand);
            }
        }
        if (early.isEmpty()) {
            return false;
        }
        int out = idx;
        for (PhaseClusterScheduler.ScheduledTarget t : early) {
            activeQueue.set(out++, t);
        }
        for (PhaseClusterScheduler.ScheduledTarget t : delayed) {
            activeQueue.set(out++, t);
        }
        for (PhaseClusterScheduler.ScheduledTarget t : sameColumnAbove) {
            activeQueue.set(out++, t);
        }
        return true;
    }

    static int itemMaxStackSize(String itemId) {
        if (itemId == null) {
            return MAX_STACK_SIZE;
        }
        String p = itemId.indexOf(':') >= 0 ? itemId.substring(itemId.indexOf(':') + 1) : itemId;
        if (p.endsWith("_pickaxe") || p.endsWith("_axe") || p.endsWith("_shovel")
                || p.endsWith("_hoe") || p.endsWith("_sword") || "shears".equals(p)
                || "flint_and_steel".equals(p) || "fishing_rod".equals(p) || "bow".equals(p)
                || "crossbow".equals(p) || "shield".equals(p) || "trident".equals(p)) {
            return 1;
        }
        return MAX_STACK_SIZE;
    }

    static int chestUsedSlots(Map<String, Integer> chestBag) {
        if (chestBag == null || chestBag.isEmpty()) {
            return 0;
        }
        int used = 0;
        for (Map.Entry<String, Integer> entry : chestBag.entrySet()) {
            int qty = entry.getValue();
            if (qty <= 0) {
                continue;
            }
            int limit = itemMaxStackSize(entry.getKey());
            used += (qty + limit - 1) / limit;
        }
        return used;
    }

    static int maxFitInChest(Map<String, Integer> chestBag, String itemId, int count) {
        if (chestBag == null || itemId == null || count <= 0) {
            return 0;
        }
        int limit = itemMaxStackSize(itemId);
        int existing = Math.max(0, chestBag.getOrDefault(itemId, 0));
        int partialRoom = (limit <= 1 || existing % limit == 0) ? 0 : (limit - (existing % limit));
        int freeSlots = Math.max(0, CHEST_SLOTS - chestUsedSlots(chestBag));
        long totalRoom = (long) partialRoom + (long) freeSlots * limit;
        return (int) Math.min(count, totalRoom);
    }

    static boolean canFitInChest(Map<String, Integer> chestBag, String itemId, int count) {
        return maxFitInChest(chestBag, itemId, count) >= count;
    }

    private int backpackUsedMaterialSlots() {
        int used = 0;
        for (Map.Entry<String, Integer> entry : carried.entrySet()) {
            int count = entry.getValue();
            if (count <= 0) {
                continue;
            }
            int limit = itemMaxStackSize(entry.getKey());
            int stacks = (count + limit - 1) / limit;
            if ("minecraft:dirt".equals(entry.getKey())) {
                // 1 of the 4 RESERVED_UTILITY_SLOTS is dedicated to scaffold dirt.
                used += Math.max(0, stacks - 1);
            } else {
                used += stacks;
            }
        }
        return used;
    }

    private int backpackUsedPhysicalSlots() {
        int used = 0;
        for (Map.Entry<String, Integer> entry : carried.entrySet()) {
            int count = entry.getValue();
            if (count <= 0) {
                continue;
            }
            int limit = itemMaxStackSize(entry.getKey());
            used += (count + limit - 1) / limit;
        }
        return used;
    }

    private int emptyUsableBackpackSlots() {
        int maxMaterialSlots = BACKPACK_TOTAL_SLOTS - RESERVED_UTILITY_SLOTS;
        return Math.max(0, maxMaterialSlots - backpackUsedMaterialSlots());
    }

    private int backpackRoomFor(String itemId) {
        return backpackRoomFor(itemId, false);
    }

    int backpackRoomFor(String itemId, boolean urgentPrimary) {
        if (itemId == null) {
            return 0;
        }
        int limit = itemMaxStackSize(itemId);
        int emptySlots = emptyUsableBackpackSlots();
        int physicalEmpty = Math.max(0, BACKPACK_TOTAL_SLOTS - backpackUsedPhysicalSlots());
        int have = carried.getOrDefault(itemId, 0);
        if ("minecraft:dirt".equals(itemId)) {
            if (have < limit) {
                int baseSlotRoom = (have > 0 || physicalEmpty > 0) ? (limit - have) : 0;
                int extraSlots = Math.min(emptySlots,
                        Math.max(0, physicalEmpty - (have == 0 && baseSlotRoom > 0 ? 1 : 0)));
                return baseSlotRoom + extraSlots * limit;
            }
            int partial = (have % limit == 0) ? 0 : (limit - (have % limit));
            return partial + Math.min(emptySlots, physicalEmpty) * limit;
        }
        int partial = (limit <= 1 || have % limit == 0) ? 0 : (limit - (have % limit));
        int usableSlots = Math.min(emptySlots, physicalEmpty);
        if (urgentPrimary && have <= 0 && usableSlots == 0 && physicalEmpty > 0) {
            usableSlots = 1;
        }
        return partial + usableSlots * limit;
    }

    private int evictItemAmountToChest(SimPos chestPos, String item, int requestedAmount) {
        if (item == null || requestedAmount <= 0) {
            return 0;
        }
        int have = carried.getOrDefault(item, 0);
        int toMove = Math.min(have, requestedAmount);
        if (toMove <= 0) {
            return 0;
        }
        Map<String, Integer> chestBag = world.containers().get(chestPos);
        int fitCount = maxFitInChest(chestBag, item, toMove);
        if (fitCount <= 0) {
            return 0;
        }
        world.restockContainer(chestPos, Map.of(item, fitCount));
        int remaining = have - fitCount;
        if (remaining <= 0) {
            carried.remove(item);
        } else {
            carried.put(item, remaining);
        }
        return fitCount;
    }

    private void evictToChestForSpace(SimPos chestPos, Map<String, Integer> wanted, String primaryItem) {
        if (wanted.isEmpty() || (wanted.size() == 1 && wanted.containsKey("minecraft:dirt"))) {
            return;
        }
        // Pass 1: Return carried non-dirt items that are outside the current fetch window (bounded by 27-slot chest).
        List<String> toReturn = new ArrayList<>();
        for (Map.Entry<String, Integer> entry : carried.entrySet()) {
            String item = entry.getKey();
            int count = entry.getValue();
            if (count > 0 && !"minecraft:dirt".equals(item) && !wanted.containsKey(item)) {
                toReturn.add(item);
            }
        }
        for (String item : toReturn) {
            int count = carried.getOrDefault(item, 0);
            if (count > 0) {
                evictItemAmountToChest(chestPos, item, count);
            }
        }

        // Pass 2: If primaryItem still cannot fit and this chest stocks it, trim excess multi-stack secondary items.
        Map<String, Integer> chestBag = world.containers().get(chestPos);
        if (primaryItem == null || backpackRoomFor(primaryItem) > 0
                || chestBag == null || chestBag.getOrDefault(primaryItem, 0) <= 0
                || carried.getOrDefault(primaryItem, 0) >= wanted.getOrDefault(primaryItem, 0)) {
            return;
        }
        for (String item : new ArrayList<>(carried.keySet())) {
            if (backpackRoomFor(primaryItem) > 0) {
                return;
            }
            if ("minecraft:dirt".equals(item) || primaryItem.equals(item)) {
                continue;
            }
            int have = carried.getOrDefault(item, 0);
            if (have > MAX_STACK_SIZE) {
                int excess = have - MAX_STACK_SIZE;
                int moved = evictItemAmountToChest(chestPos, item, excess);
                if (moved > 0) {
                    int left = carried.getOrDefault(item, 0);
                    wanted.computeIfPresent(item, (k, v) -> Math.min(v, Math.max(MAX_STACK_SIZE, left)));
                }
            }
        }
        // Pass 3: If all 32 slots hold <= 1 stack of distinct wanted items, return the farthest-out lookahead item.
        if (backpackRoomFor(primaryItem) == 0) {
            List<String> wantedOrder = new ArrayList<>(wanted.keySet());
            for (int i = wantedOrder.size() - 1; i >= 0 && backpackRoomFor(primaryItem) == 0; i--) {
                String item = wantedOrder.get(i);
                if ("minecraft:dirt".equals(item) || primaryItem.equals(item)) {
                    continue;
                }
                int have = carried.getOrDefault(item, 0);
                if (have <= 0) {
                    continue;
                }
                int limit = itemMaxStackSize(item);
                int fitCount = maxFitInChest(chestBag, item, have);
                if (fitCount <= 0) {
                    continue;
                }
                int beforeSlots = (have + limit - 1) / limit;
                int afterSlots = (have - fitCount + limit - 1) / limit;
                if (afterSlots >= beforeSlots) {
                    continue;
                }
                int moved = evictItemAmountToChest(chestPos, item, fitCount);
                if (moved > 0) {
                    int left = carried.getOrDefault(item, 0);
                    wanted.put(item, Math.min(wanted.getOrDefault(item, 0), left));
                }
            }
        }
    }

    private Map<String, Integer> buildFetchWanted(int fromCursor, String primaryItem, int minUnits) {
        Map<String, Integer> wanted = new LinkedHashMap<>();
        if (primaryItem != null) {
            wanted.put(primaryItem, Math.max(minUnits, MAX_STACK_SIZE));
        }
        if (fromCursor < activeQueue.size()) {
            PhaseClusterScheduler.ScheduledTarget first = activeQueue.get(fromCursor);
            boolean clusteredMode = first.contract().clusterId() != null;
            BuildPhase phase = first.contract().phase();
            int preloadRemaining = NEXT_PHASE_PRELOAD_ITEMS;
            boolean preloading = false;
            int end = Math.min(activeQueue.size(), fromCursor + FETCH_LOOKAHEAD_STEPS);
            for (int i = fromCursor; i < end; i++) {
                PhaseClusterScheduler.ScheduledTarget s = activeQueue.get(i);
                if (clusteredMode && s.contract().phase() != phase) {
                    if (preloading || wanted.size() >= 18) {
                        break;
                    }
                    phase = s.contract().phase();
                    preloading = true;
                }
                String item = s.state().primaryItemId();
                int units = s.state().itemUnits();
                if (item != null && units > 0) {
                    int prior = wanted.getOrDefault(item, 0);
                    int amount = Math.min(units, MAX_ITEM_PER_TRIP - prior);
                    if (preloading) {
                        amount = Math.min(amount, preloadRemaining);
                        preloadRemaining -= amount;
                    }
                    if (amount > 0) {
                        wanted.put(item, prior + amount);
                    }
                }
                String potPlant = s.state().pottedPlantItemId();
                if (potPlant != null) {
                    int prior = wanted.getOrDefault(potPlant, 0);
                    if (prior < MAX_STACK_SIZE && (!preloading || preloadRemaining > 0)) {
                        wanted.put(potPlant, prior + 1);
                        if (preloading) {
                            preloadRemaining--;
                        }
                    }
                }
                if (preloadRemaining == 0) {
                    break;
                }
            }
        }
        if (primaryItem != null) {
            wanted.merge(primaryItem, minUnits, Integer::max);
        }
        if (carried.getOrDefault("minecraft:dirt", 0) < 32 && world.totalStocked("minecraft:dirt") > 0) {
            wanted.merge("minecraft:dirt", SCAFFOLD_FETCH_BATCH, Integer::max);
        }
        return wanted;
    }

    private boolean chestHasUsefulWanted(Map<String, Integer> chestBag,
                                         Map<String, Integer> wanted,
                                         String primaryItem,
                                         int minUnits) {
        if (chestBag == null || chestBag.isEmpty()) {
            return false;
        }
        boolean needPrimary = primaryItem != null && carried.getOrDefault(primaryItem, 0) < minUnits;
        if (needPrimary) {
            return chestBag.getOrDefault(primaryItem, 0) > 0;
        }
        for (Map.Entry<String, Integer> req : wanted.entrySet()) {
            String item = req.getKey();
            if (req.getValue() > carried.getOrDefault(item, 0)
                    && chestBag.getOrDefault(item, 0) > 0
                    && backpackRoomFor(item) > 0) {
                return true;
            }
        }
        return false;
    }

    /**
     * Orders candidate supply chests by greedy Nearest-Neighbor Euclidean distance starting from {@code startPos}
     * ({@code startPos -> chest0 -> nearest chest1 -> ...}), minimizing warehouse yard sweep travel distance.
     */
    static List<SimPos> orderChestsNearestNeighbor(SimPos startPos, List<SimPos> chests) {
        if (chests == null || chests.isEmpty()) {
            return List.of();
        }
        if (chests.size() == 1 || startPos == null) {
            return List.copyOf(chests);
        }
        int n = chests.size();
        boolean[] visited = new boolean[n];
        List<SimPos> ordered = new ArrayList<>(n);
        SimPos cur = startPos;
        for (int step = 0; step < n; step++) {
            int bestIdx = -1;
            double bestDistSqr = Double.MAX_VALUE;
            for (int i = 0; i < n; i++) {
                if (visited[i]) {
                    continue;
                }
                double d = cur.distSqr(chests.get(i));
                if (d < bestDistSqr) {
                    bestDistSqr = d;
                    bestIdx = i;
                }
            }
            if (bestIdx < 0) {
                break;
            }
            visited[bestIdx] = true;
            cur = chests.get(bestIdx);
            ordered.add(cur);
        }
        return ordered;
    }

    private boolean fetchSupplyFor(int fromCursor, String primaryItem, int minUnits) {
        if (world.totalStocked(primaryItem) + carried.getOrDefault(primaryItem, 0) < minUnits) {
            return false;
        }
        stepDownFromScaffoldIfStandingOnOne();
        if (activeScaffolds.size() >= 16 && !cleaningScaffolds && npcFeet.y() <= world.spawn().y() + 3) {
            cleanAllScaffolds();
        }

        Map<String, Integer> wanted = buildFetchWanted(fromCursor, primaryItem, minUnits);
        Set<SimPos> visitedChests = new HashSet<>();
        int tripRemainingBudget = TRIP_ITEMS_LIMIT;
        int totalWithdrawnThisTrip = 0;

        // Multi-chest warehouse yard sweep: order useful stocked chests by greedy Nearest-Neighbor Euclidean
        // distance from the worker's current position (chest0 -> nearest chest1 -> ... -> site).
        while (tripRemainingBudget > 0) {
            List<SimPos> usefulChests = new ArrayList<>();
            for (Map.Entry<SimPos, Map<String, Integer>> entry : world.containers().entrySet()) {
                SimPos chestPos = entry.getKey();
                if (visitedChests.contains(chestPos)) {
                    continue;
                }
                if (chestHasUsefulWanted(entry.getValue(), wanted, primaryItem, minUnits)) {
                    usefulChests.add(chestPos);
                }
            }
            if (usefulChests.isEmpty()) {
                break;
            }
            List<SimPos> orderedChests = orderChestsNearestNeighbor(npcFeet, usefulChests);
            SimPos nextChest = orderedChests.get(0);
            visitedChests.add(nextChest);
            if (!navigateToInteractBlock(nextChest, false, false)) {
                continue;
            }
            evictToChestForSpace(nextChest, wanted, primaryItem);

            // Withdraw primaryItem first so it is never crowded out by secondary lookahead items.
            if (primaryItem != null && tripRemainingBudget > 0) {
                int targetAmt = wanted.getOrDefault(primaryItem, minUnits);
                int stillNeeded = Math.min(targetAmt - carried.getOrDefault(primaryItem, 0), tripRemainingBudget);
                int take = Math.min(stillNeeded, backpackRoomFor(primaryItem, true));
                if (take > 0) {
                    int got = world.withdrawFromContainer(nextChest, primaryItem, take);
                    if (got > 0) {
                        carried.merge(primaryItem, got, Integer::sum);
                        tripRemainingBudget -= got;
                        totalWithdrawnThisTrip += got;
                    }
                }
            }
            for (Map.Entry<String, Integer> req : wanted.entrySet()) {
                if (tripRemainingBudget <= 0) {
                    break;
                }
                String item = req.getKey();
                if (item.equals(primaryItem)) {
                    continue;
                }
                int stillNeeded = Math.min(req.getValue() - carried.getOrDefault(item, 0), tripRemainingBudget);
                if (stillNeeded <= 0) {
                    continue;
                }
                int take = Math.min(stillNeeded, backpackRoomFor(item));
                if (take <= 0) {
                    continue;
                }
                int got = world.withdrawFromContainer(nextChest, item, take);
                if (got > 0) {
                    carried.merge(item, got, Integer::sum);
                    tripRemainingBudget -= got;
                    totalWithdrawnThisTrip += got;
                }
            }
        }
        if (totalWithdrawnThisTrip > 0) {
            supplyTrips++;
        }
        return carried.getOrDefault(primaryItem, 0) >= minUnits;
    }

    private boolean ensureScaffoldDirt(int neededRise) {
        if (!survivalSupply) {
            carried.merge("minecraft:dirt", Math.max(SCAFFOLD_FETCH_BATCH, neededRise + DESCENT_DIRT_RESERVE), Integer::sum);
            return true;
        }
        if (fetchingScaffoldDirt) {
            return carried.getOrDefault("minecraft:dirt", 0) >= neededRise;
        }
        int stockedDirt = world.totalStocked("minecraft:dirt");
        int reserve = stockedDirt + carried.getOrDefault("minecraft:dirt", 0) >= neededRise + DESCENT_DIRT_RESERVE
                ? DESCENT_DIRT_RESERVE : 0;
        int required = neededRise + reserve;
        if (carried.getOrDefault("minecraft:dirt", 0) >= required) {
            return true;
        }
        if (!cleaningScaffolds && !activeScaffolds.isEmpty()
                && !activeScaffolds.contains(npcFeet.below())
                && npcFeet.y() <= world.spawn().y() + 3
                && (stockedDirt + carried.getOrDefault("minecraft:dirt", 0) < required || activeScaffolds.size() >= 12)) {
            cleanAllScaffolds();
            if (carried.getOrDefault("minecraft:dirt", 0) >= required) {
                return true;
            }
        }
        int want = Math.max(SCAFFOLD_FETCH_BATCH, required);
        if (world.totalStocked("minecraft:dirt") + carried.getOrDefault("minecraft:dirt", 0) < neededRise) {
            return false;
        }
        fetchingScaffoldDirt = true;
        try {
            stepDownFromScaffoldIfStandingOnOne();
            Map<String, Integer> wanted = cursor < activeQueue.size()
                    ? buildFetchWanted(cursor, "minecraft:dirt", want)
                    : new LinkedHashMap<>(Map.of("minecraft:dirt", want));
            wanted.merge("minecraft:dirt", want, Integer::max);
            Set<SimPos> visitedChests = new HashSet<>();
            int tripRemainingBudget = TRIP_ITEMS_LIMIT;
            int totalWithdrawn = 0;

            while (tripRemainingBudget > 0) {
                List<SimPos> usefulChests = new ArrayList<>();
                for (Map.Entry<SimPos, Map<String, Integer>> entry : world.containers().entrySet()) {
                    SimPos chestPos = entry.getKey();
                    if (visitedChests.contains(chestPos)) {
                        continue;
                    }
                    if (chestHasUsefulWanted(entry.getValue(), wanted, "minecraft:dirt", required)) {
                        usefulChests.add(chestPos);
                    }
                }
                if (usefulChests.isEmpty()) {
                    break;
                }
                List<SimPos> orderedChests = orderChestsNearestNeighbor(npcFeet, usefulChests);
                SimPos nextChest = orderedChests.get(0);
                visitedChests.add(nextChest);
                if (!navigateToInteractBlock(nextChest, false, false)) {
                    continue;
                }
                evictToChestForSpace(nextChest, wanted, "minecraft:dirt");
                int dirtNeed = Math.min(wanted.getOrDefault("minecraft:dirt", want) - carried.getOrDefault("minecraft:dirt", 0),
                        tripRemainingBudget);
                int dirtTake = Math.min(dirtNeed, backpackRoomFor("minecraft:dirt", true));
                if (dirtTake > 0) {
                    int got = world.withdrawFromContainer(nextChest, "minecraft:dirt", dirtTake);
                    if (got > 0) {
                        carried.merge("minecraft:dirt", got, Integer::sum);
                        tripRemainingBudget -= got;
                        totalWithdrawn += got;
                    }
                }
                for (Map.Entry<String, Integer> req : wanted.entrySet()) {
                    if (tripRemainingBudget <= 0) {
                        break;
                    }
                    String item = req.getKey();
                    if ("minecraft:dirt".equals(item)) {
                        continue;
                    }
                    int stillNeeded = Math.min(req.getValue() - carried.getOrDefault(item, 0), tripRemainingBudget);
                    int take = Math.min(stillNeeded, backpackRoomFor(item));
                    if (take > 0) {
                        int got = world.withdrawFromContainer(nextChest, item, take);
                        if (got > 0) {
                            carried.merge(item, got, Integer::sum);
                            tripRemainingBudget -= got;
                            totalWithdrawn += got;
                        }
                    }
                }
            }
            if (totalWithdrawn > 0) {
                supplyTrips++;
            }
            return carried.getOrDefault("minecraft:dirt", 0) >= neededRise;
        } finally {
            fetchingScaffoldDirt = false;
        }
    }

    private double walkedPathDistance(List<SimPos> path) {
        if (path == null || path.size() < 2) {
            return 0.0;
        }
        double dist = 0.0;
        SimVec3 prev = world.standPoint(path.get(0));
        for (int i = 1; i < path.size(); i++) {
            SimVec3 next = world.standPoint(path.get(i));
            dist += prev.distanceTo(next);
            prev = next;
        }
        return dist;
    }

    private List<SimPos> collectCoReachableReadyNeighbors(PhaseClusterScheduler.ScheduledTarget step, SimPos targetPos) {
        List<SimPos> neighbors = new ArrayList<>(CO_REACH_LOOKAHEAD);
        BuildPhase phase = step.contract().phase();
        int limit = Math.min(activeQueue.size(), cursor + CO_REACH_LOOKAHEAD + 1);
        for (int i = cursor + 1; i < limit; i++) {
            PhaseClusterScheduler.ScheduledTarget cand = activeQueue.get(i);
            if (cand.contract().phase() != phase || isRecloseStep(cand)) {
                break;
            }
            if (!withinSafeDrainYWindow(step, cand, true)
                    || cand.state().isUpperHalf() || cand.state().isPairedLower()
                    || activeScaffolds.contains(cand.world())
                    || !hasCarriedInventoryFor(cand)) {
                continue;
            }
            if (cand.world().distSqr(targetPos) <= 81) {
                neighbors.add(cand.world());
            }
        }
        return neighbors;
    }

    private double coReachabilityBonus(SimPos stance, List<SimPos> readyNeighbors) {
        if (readyNeighbors.isEmpty()) {
            return 0.0;
        }
        int coReachable = VoxelReach.countCoReachableTargets(world, stance, readyNeighbors, CO_REACH_LOOKAHEAD);
        return coReachable * CO_REACH_BONUS_PER_TARGET;
    }

    private boolean tryPlaceGeodesicallyCloserTarget(PhaseClusterScheduler.ScheduledTarget head,
                                                     VoxelPathfinder.LocalDistanceField field,
                                                     double maxAllowedCost) {
        if (maxAllowedCost <= 0.0 || field == null) {
            return false;
        }
        BuildPhase phase = head.contract().phase();
        int limit = Math.min(activeQueue.size(), cursor + NEARBY_GEODESIC_SWAP_LOOKAHEAD + 1);
        double maxDistSqr = (maxAllowedCost + 4.5) * (maxAllowedCost + 4.5);

        // Pre-filter to at most 8 spatially nearest ready candidates in O(1) per step before stance checks.
        int[] topIdx = new int[8];
        double[] topDist = new double[8];
        int topCount = 0;
        for (int i = cursor + 1; i < limit; i++) {
            PhaseClusterScheduler.ScheduledTarget cand = activeQueue.get(i);
            if (cand.contract().phase() != phase || isRecloseStep(cand)) {
                break;
            }
            if (!withinSafeDrainYWindow(head, cand, false)
                    || cand.state().isUpperHalf() || cand.state().isPairedLower()
                    || activeScaffolds.contains(cand.world())
                    || !world.getBlock(cand.world()).isAir()
                    || !hasCarriedInventoryFor(cand)) {
                continue;
            }
            double dSqr = cand.world().distSqr(npcFeet);
            if (dSqr > maxDistSqr) {
                continue;
            }
            if (topCount < 8 || dSqr < topDist[topCount - 1]) {
                int pos = topCount < 8 ? topCount++ : 7;
                while (pos > 0 && dSqr < topDist[pos - 1]) {
                    topDist[pos] = topDist[pos - 1];
                    topIdx[pos] = topIdx[pos - 1];
                    pos--;
                }
                topDist[pos] = dSqr;
                topIdx[pos] = i;
            }
        }
        if (topCount == 0) {
            return false;
        }

        int bestIdx = -1;
        SimPos bestStance = null;
        double bestCost = maxAllowedCost;
        for (int k = 0; k < topCount; k++) {
            int i = topIdx[k];
            PhaseClusterScheduler.ScheduledTarget cand = activeQueue.get(i);
            if (wouldSealOrBuryUnplacedNeighbor(cand.world(), cand.state(), true)) {
                continue;
            }
            List<SimPos> candStances = VoxelReach.candidateStances(world, cand.world(), null, 3);
            List<SimPos> reachableStances = new ArrayList<>(candStances.size());
            for (SimPos st : candStances) {
                if (field.isReachable(st) && field.costTo(st) < bestCost) {
                    reachableStances.add(st);
                }
            }
            if (reachableStances.isEmpty()) {
                continue;
            }
            reachableStances.sort(Comparator.comparingDouble(field::costTo));
            for (SimPos st : reachableStances) {
                double c = field.costTo(st);
                if (c >= bestCost) {
                    break;
                }
                if (choosePlacementAim(world, cand.world(), cand.state(), this.replicaBlueprint, st) != null
                        && !wouldTrapWorkerInChamber(st, cand.world(), cand.state())) {
                    bestCost = c;
                    bestStance = st;
                    bestIdx = i;
                    break;
                }
            }
            if (bestIdx >= 0 && bestCost <= 1.5) {
                break;
            }
        }
        if (bestIdx < 0 || bestStance == null) {
            return false;
        }
        List<SimPos> path = field.pathTo(bestStance);
        if (path.isEmpty()) {
            return false;
        }
        PhaseClusterScheduler.ScheduledTarget chosen = activeQueue.get(bestIdx);
        travelDistance += walkedPathDistance(path);
        npcFeet = bestStance;
        VoxelReach.AimHit aim = choosePlacementAim(world, chosen.world(), chosen.state(), this.replicaBlueprint, npcFeet);
        if (aim != null && !wouldTrapWorkerInChamber(npcFeet, chosen.world(), chosen.state())
                && commitPlacement(chosen, aim)) {
            activeQueue.remove(bestIdx);
            activeQueue.add(cursor, chosen);
            return true;
        }
        return false;
    }

    private boolean attemptEmbodiedPlacement(PhaseClusterScheduler.ScheduledTarget step) {
        SimPos targetPos = step.world();
        SimBlockState desired = step.state();
        if (!isRecloseStep(step) && !isSoleStepBeforeReclose(step)
                && wouldSealOrBuryUnplacedNeighbor(targetPos, desired, false)) {
            return false;
        }
        boolean replica = this.replicaBlueprint;

        if (world.canStand(npcFeet)) {
            VoxelReach.AimHit direct = choosePlacementAim(world, targetPos, desired, replica, npcFeet);
            if (direct != null && !wouldTrapWorkerInChamber(npcFeet, targetPos, desired)) {
                return commitPlacement(step, direct);
            }
        }

        List<SimPos> candidates = VoxelReach.candidateStances(world, targetPos, null, 3);
        VoxelPathfinder.LocalDistanceField localField = null;
        boolean clusteredStep = step.contract().clusterId() != null
                && !isRecloseStep(step)
                && !"helper".equals(step.contract().clusterId());
        if (clusteredStep && !candidates.isEmpty() && !activeScaffolds.contains(npcFeet.below()) && world.canStand(npcFeet)) {
            localField = VoxelPathfinder.computeLocalDistanceField(
                    world, npcFeet, LOCAL_FIELD_RADIUS, LOCAL_FIELD_MAX_STEPS, LOCAL_FIELD_MAX_EXPANDED, worldEpoch
            );
            List<SimPos> localCandidates = new ArrayList<>(candidates.size());
            for (SimPos stance : candidates) {
                if (localField.isReachable(stance)) {
                    localCandidates.add(stance);
                }
            }
            if (!localCandidates.isEmpty()) {
                final VoxelPathfinder.LocalDistanceField fieldRef = localField;
                localCandidates.sort(Comparator.comparingDouble(fieldRef::costTo));
                List<SimPos> readyNeighbors = localCandidates.size() > 1
                        ? collectCoReachableReadyNeighbors(step, targetPos)
                        : List.of();
                double maxDetour = readyNeighbors.isEmpty() ? 0.0 : CO_REACH_MAX_DETOUR;
                List<SimPos> localValid = new ArrayList<>(GEODESIC_STANCE_SAMPLE_LIMIT);
                double bestGeoCost = Double.POSITIVE_INFINITY;
                int bestStanceY = Integer.MIN_VALUE;
                for (SimPos stance : localCandidates) {
                    double geoCost = fieldRef.costTo(stance);
                    if (!localValid.isEmpty()
                            && (localValid.size() >= GEODESIC_STANCE_SAMPLE_LIMIT || geoCost > bestGeoCost + maxDetour)) {
                        break;
                    }
                    // Never drop to a lower elevation solely for a co-reachability detour (avoids losing roof/scaffold height).
                    if (!localValid.isEmpty() && geoCost > bestGeoCost + 1e-6 && stance.y() < bestStanceY) {
                        continue;
                    }
                    if (choosePlacementAim(world, targetPos, desired, replica, stance) != null) {
                        if (localValid.isEmpty()) {
                            bestGeoCost = geoCost;
                            bestStanceY = stance.y();
                        }
                        localValid.add(stance);
                    }
                }
                if (!localValid.isEmpty()) {
                    if (localValid.size() > 1 && !readyNeighbors.isEmpty()) {
                        Map<SimPos, Double> hubScores = new HashMap<>(localValid.size() * 2);
                        for (SimPos st : localValid) {
                            hubScores.put(st, fieldRef.costTo(st) - coReachabilityBonus(st, readyNeighbors));
                        }
                        localValid.sort(Comparator.comparingDouble(hubScores::get));
                    }
                    // If the current head requires a long walk (>3.5 blocks), check whether an upcoming ready target
                    // in the same BuildPhase is much closer geodesically in our already-computed LocalDistanceField.
                    if (bestGeoCost > NEARBY_GEODESIC_TRIGGER_COST
                            && cursor < activeQueue.size() && activeQueue.get(cursor) == step) {
                        if (tryPlaceGeodesicallyCloserTarget(step, fieldRef, bestGeoCost - 1.5)) {
                            return true;
                        }
                    }
                    for (SimPos chosen : localValid) {
                        if (!wouldTrapWorkerInChamber(chosen, targetPos, desired)) {
                            List<SimPos> path = fieldRef.pathTo(chosen);
                            if (!path.isEmpty()) {
                                travelDistance += walkedPathDistance(path);
                                npcFeet = chosen;
                                VoxelReach.AimHit verifyAim = choosePlacementAim(world, targetPos, desired, replica, npcFeet);
                                if (verifyAim != null && !wouldTrapWorkerInChamber(npcFeet, targetPos, desired)) {
                                    return commitPlacement(step, verifyAim);
                                }
                            }
                        }
                    }
                } else if (cursor < activeQueue.size() && activeQueue.get(cursor) == step) {
                    // Current head has no local ground stance (far away or needs scaffold): finish nearby ready
                    // targets in the same BuildPhase within <= 3.5 walkable blocks before walking away or scaffolding.
                    if (tryPlaceGeodesicallyCloserTarget(step, fieldRef, NEARBY_GEODESIC_TRIGGER_COST)) {
                        return true;
                    }
                }
            } else if (cursor < activeQueue.size() && activeQueue.get(cursor) == step) {
                if (tryPlaceGeodesicallyCloserTarget(step, localField, NEARBY_GEODESIC_TRIGGER_COST)) {
                    return true;
                }
            }
        }

        List<SimPos> validStances = new ArrayList<>(candidates.size());
        for (SimPos stance : candidates) {
            if (localField != null && localField.isReachable(stance)) {
                continue;
            }
            if (choosePlacementAim(world, targetPos, desired, replica, stance) != null) {
                validStances.add(stance);
            }
        }
        if (!validStances.isEmpty() && moveWorkerToAny(validStances, targetPos)) {
            VoxelReach.AimHit verifyAim = choosePlacementAim(world, targetPos, desired, replica, npcFeet);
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
                VoxelReach.AimHit safeAim = choosePlacementAim(world, targetPos, desired, replica, npcFeet);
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
        return placeViaTemporaryClickAnchor(step, replica);
    }

    /**
     * Pure-survival temporary click-anchor ("angel/helper block" placed against a real existing neighbor):
     * when a self-surviving directional block (e.g. overhanging {@code axis=y} jetty post, upside-down stair,
     * or {@code type=top} slab) already satisfies {@link VoxelReach#canSurviveAt} without temporary support
     * yet lacks the required {@code UP}/{@code DOWN}/horizontal face to orient its placement state, legally place
     * 1 temporary {@code DIRT} block at an adjacent air cell, place {@code step} against it, and reclaim if exposed.
     */
    private boolean placeViaTemporaryClickAnchor(PhaseClusterScheduler.ScheduledTarget step, boolean replica) {
        SimPos targetPos = step.world();
        SimBlockState desired = step.state();
        if (desired.isGravityBlock() || desired.isLight() || desired.isDoor() || desired.isCarpet()
                || desired.isFlowerPotOrPotted() || !VoxelReach.canSurviveAt(world, targetPos, desired)) {
            return false;
        }
        if (!needsTemporaryOrientationAnchor(targetPos, desired)) {
            return false;
        }
        List<SimPos> helperCells = candidateClickAnchorCells(targetPos, desired);
        for (SimPos helperPos : helperCells) {
            if (!canScaffoldCell(helperPos) || helperPos.equals(npcFeet) || helperPos.equals(npcFeet.above())) {
                continue;
            }
            if (!ensureScaffoldDirt(1)) {
                continue;
            }
            if (!placeTemporaryHelperDirt(helperPos)) {
                continue;
            }
            // Now place the actual target against the newly placed helper dirt!
            boolean placedTarget = false;
            if (world.canStand(npcFeet)) {
                VoxelReach.AimHit direct = choosePlacementAim(world, targetPos, desired, replica, npcFeet);
                if (direct != null && !wouldTrapWorkerInChamber(npcFeet, targetPos, desired)) {
                    placedTarget = commitPlacement(step, direct);
                }
            }
            if (!placedTarget) {
                List<SimPos> postStances = new ArrayList<>();
                for (SimPos st : VoxelReach.candidateStances(world, targetPos, world.standPoint(npcFeet), 3)) {
                    if (choosePlacementAim(world, targetPos, desired, replica, st) != null
                            && !wouldTrapWorkerInChamber(st, targetPos, desired)) {
                        postStances.add(st);
                    }
                }
                if (!postStances.isEmpty() && moveWorkerToAny(postStances, targetPos)) {
                    VoxelReach.AimHit aim = choosePlacementAim(world, targetPos, desired, replica, npcFeet);
                    if (aim != null && !wouldTrapWorkerInChamber(npcFeet, targetPos, desired)) {
                        placedTarget = commitPlacement(step, aim);
                    }
                }
            }
            if (!placedTarget) {
                placedTarget = placeViaTemporaryScaffold(step, replica);
            }
            if (!placedTarget) {
                List<SimPos> postStances = new ArrayList<>();
                for (SimPos st : VoxelReach.candidateStances(world, targetPos, world.standPoint(npcFeet), 3)) {
                    if (choosePlacementAim(world, targetPos, desired, replica, st) != null
                            && !wouldTrapWorkerInChamber(st, targetPos, desired)) {
                        postStances.add(st);
                    }
                }
                if (!postStances.isEmpty()) {
                    placedTarget = climbOntoPlatformForStances(postStances, step, replica);
                }
            }
            // Immediately reclaim helperPos if within legal break reach & LOS; if target failed, reclaim column.
            if (world.canStand(npcFeet) && activeScaffolds.contains(helperPos)
                    && VoxelReach.chooseBreakAim(world, helperPos, npcFeet, true) != null) {
                setWorldBlock(helperPos, SimBlockState.AIR);
                activeScaffolds.remove(helperPos);
                scaffoldsReclaimed++;
                if (survivalSupply) {
                    carried.merge("minecraft:dirt", 1, Integer::sum);
                }
            } else if (!placedTarget && activeScaffolds.contains(helperPos)) {
                reclaimScaffoldColumnDownTo(helperPos);
            }
            if (placedTarget) {
                return true;
            }
        }
        return false;
    }

    private boolean needsTemporaryOrientationAnchor(SimPos targetPos, SimBlockState desired) {
        String axis = desired.properties().get("axis");
        if (axis != null) {
            return switch (axis) {
                case "y" -> !hasClickableAt(targetPos.below()) && !hasClickableAt(targetPos.above());
                case "x" -> !hasClickableAt(targetPos.relative(SimFace.WEST))
                        && !hasClickableAt(targetPos.relative(SimFace.EAST));
                case "z" -> !hasClickableAt(targetPos.relative(SimFace.NORTH))
                        && !hasClickableAt(targetPos.relative(SimFace.SOUTH));
                default -> false;
            };
        }
        if (desired.isSlab() && !desired.isDoubleSlab()) {
            if (desired.isTopSlab()) {
                if (hasClickableAt(targetPos.above())) {
                    return false;
                }
                for (SimFace f : SimFace.HORIZONTAL) {
                    SimPos nb = targetPos.relative(f);
                    if (hasClickableAt(nb) && !(world.getBlock(nb).id().equals(desired.id()) && world.getBlock(nb).isBottomSlab())) {
                        return false;
                    }
                }
                return true;
            }
            if (hasClickableAt(targetPos.below())) {
                return false;
            }
            for (SimFace f : SimFace.HORIZONTAL) {
                SimPos nb = targetPos.relative(f);
                if (hasClickableAt(nb) && !(world.getBlock(nb).id().equals(desired.id()) && world.getBlock(nb).isTopSlab())) {
                    return false;
                }
            }
            return true;
        }
        if (desired.isTrapdoor()) {
            boolean top = "top".equals(desired.properties().get("half"));
            if (hasClickableAt(top ? targetPos.above() : targetPos.below())) {
                return false;
            }
            SimFace facing = SimFace.byName(desired.properties().get("facing"));
            if (facing != null && facing.isHorizontal()) {
                return !hasClickableAt(targetPos.relative(facing.opposite()));
            }
            for (SimFace f : SimFace.HORIZONTAL) {
                if (hasClickableAt(targetPos.relative(f))) {
                    return false;
                }
            }
            return true;
        }
        if (desired.isStair()) {
            boolean top = "top".equals(desired.properties().get("half"));
            if (hasClickableAt(top ? targetPos.above() : targetPos.below())) {
                return false;
            }
            for (SimFace f : SimFace.HORIZONTAL) {
                if (hasClickableAt(targetPos.relative(f))) {
                    return false;
                }
            }
            return true;
        }
        return false;
    }

    private boolean hasClickableAt(SimPos pos) {
        return world.inBounds(pos) && !world.isProtectedFacility(pos) && world.getBlock(pos).canClickForSupport();
    }

    private List<SimPos> candidateClickAnchorCells(SimPos targetPos, SimBlockState desired) {
        List<SimPos> list = new ArrayList<>(6);
        String axis = desired.properties().get("axis");
        if ("y".equals(axis)) {
            list.add(targetPos.below());
            list.add(targetPos.above());
            return list;
        }
        if ("x".equals(axis)) {
            list.add(targetPos.relative(SimFace.WEST));
            list.add(targetPos.relative(SimFace.EAST));
            return list;
        }
        if ("z".equals(axis)) {
            list.add(targetPos.relative(SimFace.NORTH));
            list.add(targetPos.relative(SimFace.SOUTH));
            return list;
        }
        if (desired.isTrapdoor()) {
            SimFace facing = SimFace.byName(desired.properties().get("facing"));
            if (facing != null && facing.isHorizontal()) {
                list.add(targetPos.relative(facing.opposite()));
            }
            boolean top = "top".equals(desired.properties().get("half"));
            list.add(top ? targetPos.above() : targetPos.below());
            return list;
        }
        if (desired.isTopSlab() || (desired.isStair() && "top".equals(desired.properties().get("half")))) {
            list.add(targetPos.above());
            for (SimFace f : SimFace.HORIZONTAL) {
                list.add(targetPos.relative(f));
            }
            return list;
        }
        list.add(targetPos.below());
        for (SimFace f : SimFace.HORIZONTAL) {
            list.add(targetPos.relative(f));
        }
        return list;
    }

    private boolean placeTemporaryHelperDirt(SimPos helperPos) {
        if (!canScaffoldCell(helperPos) || (survivalSupply && carried.getOrDefault("minecraft:dirt", 0) <= 0)) {
            return false;
        }
        if (world.canStand(npcFeet)
                && VoxelReach.choosePlacementAim(world, helperPos, SimBlockState.DIRT, false, npcFeet) != null
                && !wouldTrapWorkerInChamber(npcFeet, helperPos, SimBlockState.DIRT)) {
            if (survivalSupply) {
                carried.put("minecraft:dirt", carried.get("minecraft:dirt") - 1);
            }
            setWorldBlock(helperPos, SimBlockState.DIRT);
            activeScaffolds.add(helperPos);
            scaffoldsPlaced++;
            return true;
        }
        List<SimPos> stances = new ArrayList<>();
        for (SimPos st : VoxelReach.candidateStances(world, helperPos, world.standPoint(npcFeet), 2)) {
            if (VoxelReach.choosePlacementAim(world, helperPos, SimBlockState.DIRT, false, st) != null
                    && !wouldTrapWorkerInChamber(st, helperPos, SimBlockState.DIRT)) {
                stances.add(st);
            }
        }
        if (!stances.isEmpty() && moveWorkerToAny(stances, helperPos)
                && VoxelReach.choosePlacementAim(world, helperPos, SimBlockState.DIRT, false, npcFeet) != null) {
            if (survivalSupply) {
                carried.put("minecraft:dirt", carried.get("minecraft:dirt") - 1);
            }
            setWorldBlock(helperPos, SimBlockState.DIRT);
            activeScaffolds.add(helperPos);
            scaffoldsPlaced++;
            return true;
        }
        PhaseClusterScheduler.ScheduledTarget dummy = new PhaseClusterScheduler.ScheduledTarget(
                -1, helperPos, helperPos, SimBlockState.DIRT,
                new StepContract(BuildPhase.STRUCTURE, "helper", false)
        );
        if (placeViaTemporaryScaffold(dummy, false)) {
            // Convert placed helper dirt from formal counter to temporary scaffold accounting!
            placedBlocks--;
            placedByPhase.merge(BuildPhase.STRUCTURE, -1, Integer::sum);
            activeScaffolds.add(helperPos);
            scaffoldsPlaced++;
            return true;
        }
        return false;
    }

    /**
     * When a ridge/interior roof block has valid stances on top of a sloped roof whose eaves are >4.5 blocks
     * away horizontally, pillar up at an outer eave of that roof wing, legally step onto the roof eave via
     * {@link VoxelPathfinder}, and walk up the roof stairs to place the target.
     */
    private boolean climbOntoPlatformForStances(List<SimPos> validStances,
                                                PhaseClusterScheduler.ScheduledTarget step,
                                                boolean replica) {
        SimPos targetPos = step.world();
        SimBlockState desired = step.state();

        List<SimConstructionSafety.EaveScaffoldRoute> routes = SimConstructionSafety.findEavePlatformScaffoldRoutes(
                world, npcFeet, validStances, targetPos,
                world.areaMin().y(), world.areaMax().y(), this::canScaffoldCell
        );
        if (routes.isEmpty()) {
            return false;
        }

        Map<Long, SimConstructionSafety.EaveScaffoldRoute> byBase = new LinkedHashMap<>();
        List<SimPos> allBases = new ArrayList<>();
        int maxRequired = 0;
        for (SimConstructionSafety.EaveScaffoldRoute cand : routes) {
            if (byBase.putIfAbsent(cand.base().asLong(), cand) == null) {
                allBases.add(cand.base());
                int res = cand.workY() > world.spawn().y() + SAFE_LEDGE_DROP ? 2 : 0;
                maxRequired = Math.max(maxRequired, cand.rise() + res);
            }
        }
        SimConstructionSafety.EaveScaffoldRoute firstRoute = routes.get(0);
        int firstRequired = firstRoute.rise() + (firstRoute.workY() > world.spawn().y() + SAFE_LEDGE_DROP ? DESCENT_DIRT_RESERVE : 0);
        ensureScaffoldDirt(Math.min(maxRequired, firstRequired));
        Set<Long> failedBases = new HashSet<>();
        for (int attempt = 0; attempt < 3; attempt++) {
            int haveDirt = survivalSupply ? carried.getOrDefault("minecraft:dirt", 0) : maxRequired;
            List<SimPos> affordable = new ArrayList<>(allBases.size());
            for (SimPos b : allBases) {
                if (failedBases.contains(b.asLong())) {
                    continue;
                }
                SimConstructionSafety.EaveScaffoldRoute r = byBase.get(b.asLong());
                int req = r.rise() + (r.workY() > world.spawn().y() + SAFE_LEDGE_DROP ? DESCENT_DIRT_RESERVE : 0);
                if (req <= haveDirt) {
                    affordable.add(b);
                }
            }
            boolean reachedBase = !affordable.isEmpty() && moveWorkerToAny(affordable, targetPos);
            if (!reachedBase && affordable.size() < allBases.size() - failedBases.size() && ensureScaffoldDirt(maxRequired)) {
                int updatedDirt = survivalSupply ? carried.getOrDefault("minecraft:dirt", 0) : maxRequired;
                affordable.clear();
                for (SimPos b : allBases) {
                    if (failedBases.contains(b.asLong())) {
                        continue;
                    }
                    SimConstructionSafety.EaveScaffoldRoute r = byBase.get(b.asLong());
                    int req = r.rise() + (r.workY() > world.spawn().y() + SAFE_LEDGE_DROP ? DESCENT_DIRT_RESERVE : 0);
                    if (req <= updatedDirt) {
                        affordable.add(b);
                    }
                }
                reachedBase = !affordable.isEmpty() && moveWorkerToAny(affordable, targetPos);
            }
            if (!reachedBase) {
                break;
            }
            SimConstructionSafety.EaveScaffoldRoute chosen = byBase.get(npcFeet.asLong());
            if (chosen == null) {
                break;
            }
            int chosenReq = chosen.rise() + (chosen.workY() > world.spawn().y() + SAFE_LEDGE_DROP ? DESCENT_DIRT_RESERVE : 0);
            if (!activeScaffolds.isEmpty() && !activeScaffolds.contains(npcFeet.below())
                    && npcFeet.y() <= world.spawn().y() + 3
                    && survivalSupply
                    && carried.getOrDefault("minecraft:dirt", 0) + world.totalStocked("minecraft:dirt") < chosenReq + 8) {
                cleanAllScaffolds();
            }
            if (!ensureScaffoldDirt(chosenReq)) {
                failedBases.add(chosen.base().asLong());
                continue;
            }
            if (!npcFeet.equals(chosen.base()) && !moveWorkerTo(chosen.base())) {
                failedBases.add(chosen.base().asLong());
                continue;
            }
            if (pillarUpAtCurrentColumn(chosen.workY())) {
                VoxelPathfinder.PathResult stepOntoEave = VoxelPathfinder.findPath(world, npcFeet, chosen.eaveFeet(), 4);
                if (stepOntoEave.reachable()) {
                    travelDistance += stepOntoEave.distance();
                    npcFeet = chosen.eaveFeet();
                    if (activeScaffolds.contains(targetPos)) {
                        reclaimExposedScaffoldColumnFromRim(npcFeet, chosen.base().x(), chosen.base().z(), chosen.workY() - 1);
                    }
                    if (moveWorkerToAny(validStances, targetPos)) {
                        VoxelReach.AimHit aim = choosePlacementAim(world, targetPos, desired, replica, npcFeet);
                        if (aim != null && !wouldTrapWorkerInChamber(npcFeet, targetPos, desired)) {
                            return commitPlacement(step, aim);
                        }
                    }
                }
            }
            failedBases.add(chosen.base().asLong());
        }
        return false;
    }

    private boolean placeViaTemporaryScaffold(PhaseClusterScheduler.ScheduledTarget step, boolean replica) {
        SimPos targetPos = step.world();
        SimBlockState desired = step.state();

        if (activeScaffolds.contains(npcFeet.below())
                && npcFeet.distManhattan(new SimPos(targetPos.x(), npcFeet.y(), targetPos.z())) <= 4) {
            int maxWorkY = Math.min(world.areaMax().y() + 1, targetPos.y() + 2);
            for (int workY = npcFeet.y() + 1; workY <= maxWorkY; workY++) {
                if (canPillarFromTo(npcFeet, workY, targetPos, desired, replica)) {
                    int rise = workY - npcFeet.y();
                    int reserve = (workY - world.spawn().y() > SAFE_LEDGE_DROP) ? DESCENT_DIRT_RESERVE : 0;
                    if (!wouldTrapWorkerInChamber(npcFeet, targetPos, desired)
                            && (!survivalSupply || carried.getOrDefault("minecraft:dirt", 0) >= rise + reserve)
                            && pillarUpAtCurrentColumn(workY)) {
                        VoxelReach.AimHit aim = choosePlacementAim(world, targetPos, desired, replica, npcFeet);
                        if (aim != null) {
                            return commitPlacement(step, aim);
                        }
                    }
                    break;
                }
            }
        }

        int maxWorkY = Math.min(world.areaMax().y() + 1, targetPos.y() + 2);
        int minBaseY = Math.max(world.areaMin().y(), targetPos.y() - 28);

        record ScaffoldCandidate(SimPos base, int workY, int rise, int requiredDirt, double score) {}
        List<ScaffoldCandidate> routes = new ArrayList<>();

        int minAimWorkY = Math.max(minBaseY + 1, targetPos.y() - 4);
        for (int dx = -VoxelReach.STANCE_RADIUS; dx <= VoxelReach.STANCE_RADIUS; dx++) {
            for (int dz = -VoxelReach.STANCE_RADIUS; dz <= VoxelReach.STANCE_RADIUS; dz++) {
                if (dx * dx + dz * dz > 18) {
                    continue;
                }
                boolean directlyUnderTarget = (dx == 0 && dz == 0);
                int bx = targetPos.x() + dx;
                int bz = targetPos.z() + dz;
                int colMaxWorkY = directlyUnderTarget ? Math.min(maxWorkY, targetPos.y() - 2) : maxWorkY;
                int chosenWorkY = -1;
                for (int workY = minAimWorkY; workY <= colMaxWorkY; workY++) {
                    SimPos dirtCell = new SimPos(bx, workY - 1, bz);
                    SimPos topFeet = new SimPos(bx, workY, bz);
                    if (!canScaffoldCell(dirtCell)
                            || !world.canTravelAt(topFeet)
                            || !world.canTravelAt(topFeet.above())
                            || !world.getBlock(topFeet).isAir()
                            || !world.getBlock(topFeet.above()).isAir()) {
                        continue;
                    }
                    if (aimFromHypotheticalScaffold(topFeet, workY - 1, targetPos, desired, replica)) {
                        chosenWorkY = workY;
                        break;
                    }
                }
                if (chosenWorkY < 0) {
                    continue;
                }
                for (int by = chosenWorkY - 1; by >= minBaseY; by--) {
                    SimPos base = new SimPos(bx, by, bz);
                    if (world.canStand(base)) {
                        if (canScaffoldCell(base)
                                && world.standY(base) >= base.y() - 0.125
                                && !world.isProtectedFacility(base.below())
                                && world.getBlock(base.below()).canClickForSupport()) {
                            int rise = chosenWorkY - by;
                            int reserve = (chosenWorkY > world.spawn().y() + SAFE_LEDGE_DROP) ? DESCENT_DIRT_RESERVE : 0;
                            double score = rise * 4.0 + base.distSqr(npcFeet) * 0.25;
                            routes.add(new ScaffoldCandidate(base, chosenWorkY, rise, rise + reserve, score));
                        }
                        break;
                    }
                    if (!canScaffoldCell(base)
                            || !world.canTravelAt(base.above())
                            || !world.getBlock(base.above()).isAir()) {
                        break;
                    }
                }
            }
        }

        routes.sort(Comparator.comparingDouble(ScaffoldCandidate::score));
        Map<Long, ScaffoldCandidate> byBase = new LinkedHashMap<>();
        List<SimPos> candidateBases = new ArrayList<>();
        int maxRequiredDirt = 0;
        for (ScaffoldCandidate cand : routes) {
            if (byBase.putIfAbsent(cand.base.asLong(), cand) == null) {
                candidateBases.add(cand.base);
                maxRequiredDirt = Math.max(maxRequiredDirt, cand.requiredDirt);
            }
        }
        if (candidateBases.isEmpty()) {
            return false;
        }
        int minReq = routes.get(0).requiredDirt;
        if (!ensureScaffoldDirt(minReq)) {
            return false;
        }
        Set<Long> failedBases = new HashSet<>();
        for (int attempt = 0; attempt < 3; attempt++) {
            List<SimPos> affordableBases = new ArrayList<>(candidateBases.size());
            int haveDirt = survivalSupply ? carried.getOrDefault("minecraft:dirt", 0) : maxRequiredDirt;
            for (SimPos base : candidateBases) {
                if (!failedBases.contains(base.asLong()) && byBase.get(base.asLong()).requiredDirt <= haveDirt) {
                    affordableBases.add(base);
                }
            }
            boolean reached = !affordableBases.isEmpty() && moveWorkerToAny(affordableBases, targetPos);
            if (!reached && affordableBases.size() < candidateBases.size() - failedBases.size()
                    && ensureScaffoldDirt(maxRequiredDirt)) {
                int updatedDirt = survivalSupply ? carried.getOrDefault("minecraft:dirt", 0) : maxRequiredDirt;
                affordableBases.clear();
                for (SimPos base : candidateBases) {
                    if (!failedBases.contains(base.asLong()) && byBase.get(base.asLong()).requiredDirt <= updatedDirt) {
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
            if (!reached) {
                break;
            }
            ScaffoldCandidate chosen = byBase.get(npcFeet.asLong());
            if (chosen == null) {
                break;
            }
            if (!ensureScaffoldDirt(chosen.requiredDirt)) {
                failedBases.add(chosen.base.asLong());
                continue;
            }
            if (!npcFeet.equals(chosen.base) && !moveWorkerTo(chosen.base)) {
                failedBases.add(chosen.base.asLong());
                continue;
            }
            if (pillarUpAtCurrentColumn(chosen.workY)) {
                VoxelReach.AimHit aim = choosePlacementAim(world, targetPos, desired, replica, npcFeet);
                if (aim != null && !wouldTrapWorkerInChamber(npcFeet, targetPos, desired)) {
                    return commitPlacement(step, aim);
                }
            }
            failedBases.add(chosen.base.asLong());
        }
        return false;
    }

    private boolean canPillarFromTo(SimPos startFeet, int workY, SimPos targetPos,
                                    SimBlockState desired, boolean replica) {
        if (world.standY(startFeet) < startFeet.y() - 0.125
                || world.isProtectedFacility(startFeet.below())
                || !world.getBlock(startFeet.below()).canClickForSupport()) {
            return false;
        }
        int x = startFeet.x();
        int z = startFeet.z();
        for (int y = startFeet.y(); y < workY; y++) {
            SimPos cell = new SimPos(x, y, z);
            if (!canScaffoldCell(cell) || !world.canTravelAt(cell.above()) || !world.getBlock(cell.above()).isAir()) {
                return false;
            }
        }
        SimPos topFeet = new SimPos(x, workY, z);
        if (!world.canTravelAt(topFeet) || !world.canTravelAt(topFeet.above())
                || !world.getBlock(topFeet).isAir() || !world.getBlock(topFeet.above()).isAir()) {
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
                        && (l.equals(world.spawn()) || (l.y() <= world.spawn().y() + 4 && isOpenToSky(l)))) {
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
        return drop >= 1 && drop <= SAFE_LEDGE_DROP;
    }

    private boolean canEscapeChamber(SimPos startFeet, int curDirt) {
        final int escapeQuota = CHAMBER_ESCAPE_CAPACITY;
        chamberVisited.clear();
        chamberVisited.add(startFeet.asLong());
        int head = 0;
        chamberQueue[0] = startFeet;
        chamberParent[0] = -1;
        int tail = 1;

        int[] dxArr = {0, 0, -1, 1};
        int[] dzArr = {-1, 1, 0, 0};

        while (head < tail) {
            int curIdx = head++;
            SimPos cur = chamberQueue[curIdx];
            if (cur.equals(world.spawn())) {
                recordEscapeCertificate(startFeet, curDirt, chamberQueue, curIdx, null);
                return true;
            }
            if (activeScaffolds.contains(cur.below())) {
                SimPos scBase = resolveScaffoldBaseFeet(cur);
                if (scBase.equals(world.spawn())
                        || (scBase.y() <= world.spawn().y() + 2 && isOpenToSky(scBase))) {
                    if (tail < escapeQuota) {
                        chamberQueue[tail] = scBase;
                        chamberParent[tail] = curIdx;
                        recordEscapeCertificate(startFeet, curDirt, chamberQueue, tail, null);
                    } else {
                        recordEscapeCertificate(startFeet, curDirt, chamberQueue, curIdx, scBase);
                    }
                    return true;
                }
                if (tail < escapeQuota && chamberVisited.add(scBase.asLong())) {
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
                if (landing == null || landing.y() >= cur.y()) {
                    continue;
                }
                boolean directEscape = landing.equals(world.spawn())
                        || (landing.y() <= world.spawn().y() + 2 && isOpenToSky(landing));
                if (!directEscape && chamberVisited.contains(landing.asLong())) {
                    continue;
                }
                if (canActuallyDropFromTo(cur, landing)
                        || (curDirt > 0 && canLegallyDescendFromEdgeWithDirt(cur, landing))) {
                    if (directEscape) {
                        recordEscapeCertificate(startFeet, curDirt, chamberQueue, curIdx, landing);
                        return true;
                    }
                    if (tail < escapeQuota && chamberVisited.add(landing.asLong())) {
                        chamberQueue[tail] = landing;
                        chamberParent[tail] = curIdx;
                        tail++;
                    }
                }
            }
            double curStandY = world.standY(cur);
            boolean headJump = world.isPassable(cur.above(2));
            for (int d = 0; d < 4; d++) {
                int nx = cur.x() + dxArr[d];
                int nz = cur.z() + dzArr[d];
                SimPos next = stepInChamber(cur, curStandY, headJump, nx, nz);
                if (next != null && tail < escapeQuota && chamberVisited.add(next.asLong())) {
                    chamberQueue[tail] = next;
                    chamberParent[tail] = curIdx;
                    tail++;
                }
            }
        }
        return false;
    }

    private SimPos stepInChamber(SimPos from, double fromStandY, boolean headJump, int nx, int nz) {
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

    private boolean isOpenToSky(SimPos feet) {
        int maxY = world.areaMax().y();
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
            return choosePlacementAim(world, targetPos, desired, replica, topFeet) != null;
        } finally {
            world.setBlock(dirtPos, prev);
        }
    }

    private boolean canScaffoldCell(SimPos pos) {
        // Strictly require air inside buildable worksite bounds (matching FakePlayersWorker.scaffoldCell).
        return world.canBuildAt(pos) && world.getBlock(pos).isAir();
    }

    private boolean pillarUpAtCurrentColumn(int targetWorkY) {
        while (npcFeet.y() < targetWorkY) {
            SimPos placeAt = npcFeet;
            if (!world.canStand(placeAt)
                    || world.standY(placeAt) < placeAt.y() - 0.125
                    || world.isProtectedFacility(placeAt.below())
                    || !world.getBlock(placeAt.below()).canClickForSupport()
                    || !canScaffoldCell(placeAt)
                    || !world.canTravelAt(placeAt.above())
                    || !world.canTravelAt(placeAt.above(2))
                    || !world.getBlock(placeAt.above()).isAir()
                    || !world.getBlock(placeAt.above(2)).isAir()) {
                return false;
            }
            if (survivalSupply) {
                int have = carried.getOrDefault("minecraft:dirt", 0);
                if (have <= 0) {
                    return false;
                }
                carried.put("minecraft:dirt", have - 1);
            }
            setWorldBlock(placeAt, SimBlockState.DIRT);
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
        String potPlant = step.state().pottedPlantItemId();
        if (survivalSupply && item != null && units > 0) {
            int have = carried.getOrDefault(item, 0);
            if (have < units) {
                return false;
            }
            if (potPlant != null && carried.getOrDefault(potPlant, 0) < 1) {
                return false;
            }
            carried.put(item, have - units);
            if (potPlant != null) {
                carried.put(potPlant, carried.get(potPlant) - 1);
            }
        }
        if (potPlant != null) {
            VoxelWorldView withPot = SimConstructionSafety.withHypotheticalPlacement(
                    world, step.world(), SimBlockState.of("minecraft:flower_pot")
            );
            if (VoxelReach.chooseBreakAim(withPot, step.world(), aim.stance(), true) == null) {
                if (survivalSupply && item != null && units > 0) {
                    carried.merge(item, units, Integer::sum);
                    carried.merge(potPlant, 1, Integer::sum);
                }
                return false;
            }
        }

        if (!activeScaffolds.contains(step.world())
                && ConnectedStateMatcher.matches(world.getBlock(step.world()), step.state())) {
            duplicatePlacements++;
        }
        setWorldBlock(step.world(), step.state());
        boolean realStep = !isRecloseStep(step)
                && !"helper".equals(step.contract().clusterId());
        if (realStep) {
            pendingPositions.remove(step.world());
        }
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
            setWorldBlock(upperPos, expectedUpper);
            if (realStep) {
                pendingPositions.remove(upperPos);
            }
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
            // If goal is at roof/elevated height right next to our scaffold top, step onto the roof first
            // ONLY if the platform stance retains a valid escape route after leaving/reclaiming the scaffold!
            if (targetCenter != null && targetCenter.y() >= npcFeet.y() - 3) {
                VoxelPathfinder.MultiGoalResult ontoPlatform = VoxelPathfinder.findPathToAny(
                        world, npcFeet, goalStances, targetCenter, 64
                );
                if (ontoPlatform.reachable()
                        && canEscapeChamberWithoutColumn(ontoPlatform.goal(), oldTopSc.x(), oldTopSc.z())) {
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

    private int currentEscapeDirt() {
        return survivalSupply ? Math.min(2, carried.getOrDefault("minecraft:dirt", 0)) : 2;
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

        // 2. Multi-hop safe ledge descent (<= SAFE_LEDGE_DROP, matching FakePlayersWorker.startDescent)
        //    or legal wall-supported step-down (only against a real clickable support face within 4.5 reach).
        boolean descendedAny = false;
        for (int hop = 0; hop < 8 && npcFeet.y() > targetHint.y() + 1; hop++) {
            Map<SimPos, Double> reachableEdges = VoxelPathfinder.reachableWithinRadius(world, npcFeet, 32, 900);
            if (survivalSupply && carried.getOrDefault("minecraft:dirt", 0) < 2 && !activeScaffolds.isEmpty()) {
                for (Map.Entry<SimPos, Double> entry : reachableEdges.entrySet()) {
                    SimPos st = entry.getKey();
                    SimPos recoverable = null;
                    for (SimPos sc : activeScaffolds) {
                        if (!sc.equals(st.below()) && VoxelReach.chooseBreakAim(world, sc, st, true) != null) {
                            recoverable = sc;
                            break;
                        }
                    }
                    if (recoverable != null) {
                        travelDistance += entry.getValue();
                        npcFeet = st;
                        while (carried.getOrDefault("minecraft:dirt", 0) < 2) {
                            SimPos nextSc = null;
                            for (SimPos sc : activeScaffolds) {
                                if (!sc.equals(npcFeet.below())
                                        && VoxelReach.chooseBreakAim(world, sc, npcFeet, true) != null) {
                                    nextSc = sc;
                                    break;
                                }
                            }
                            if (nextSc == null) {
                                break;
                            }
                            setWorldBlock(nextSc, SimBlockState.AIR);
                            activeScaffolds.remove(nextSc);
                            scaffoldsReclaimed++;
                            carried.merge("minecraft:dirt", 1, Integer::sum);
                        }
                        reachableEdges = VoxelPathfinder.reachableWithinRadius(world, npcFeet, 32, 900);
                        break;
                    }
                }
            }
            SimPos bestEdge = null;
            SimPos bestLanding = null;
            double bestDistToEdge = 0.0;
            double bestScore = Double.MAX_VALUE;
            int escapeDirt = currentEscapeDirt();

            for (Map.Entry<SimPos, Double> entry : reachableEdges.entrySet()) {
                SimPos edge = entry.getKey();
                double distToEdge = entry.getValue();
                for (SimFace side : SimFace.HORIZONTAL) {
                    SimPos l = findColumnLanding(edge, side);
                    if (l == null || l.y() >= npcFeet.y()) {
                        continue;
                    }
                    double score = distToEdge * 1.5
                            + l.distSqr(targetHint) * 0.2
                            + Math.abs(l.y() - targetHint.y()) * 3.0;
                    if (score >= bestScore || !canLegallyDescendFromEdge(edge, l)) {
                        continue;
                    }
                    if (l.equals(world.spawn())
                            || (l.y() <= world.spawn().y() + 2 && isOpenToSky(l))
                            || canEscapeChamber(l, escapeDirt)) {
                        bestScore = score;
                        bestEdge = edge;
                        bestLanding = l;
                        bestDistToEdge = distToEdge;
                    }
                }
            }

            if (bestEdge == null || bestLanding == null) {
                break;
            }
            travelDistance += bestDistToEdge;
            npcFeet = bestEdge;

            SimPos currentLanding = bestLanding;
            int stepGuard = 24;
            while (currentLanding != null && npcFeet.y() - currentLanding.y() > SAFE_LEDGE_DROP && stepGuard-- > 0) {
                SimPos prevUnderfoot = activeScaffolds.contains(npcFeet.below()) ? npcFeet.below() : null;
                SimPos placedStepDirt = null;
                SimPos nextLandingBelow = null;
                // Search adjacent horizontal columns around npcFeet so alternating 2-column wall steps never self-occlude!
                for (SimFace side : SimFace.HORIZONTAL) {
                    SimPos colLanding = findColumnLanding(npcFeet, side);
                    if (colLanding == null || colLanding.y() >= npcFeet.y()) {
                        continue;
                    }
                    int cx = colLanding.x();
                    int cz = colLanding.z();
                    for (int stepDrop = VoxelPathfinder.MAX_SAFE_DROP; stepDrop >= 1; stepDrop--) {
                        SimPos candDirt = new SimPos(cx, npcFeet.y() - 1 - stepDrop, cz);
                        if (!canScaffoldCell(candDirt)
                                || !world.canTravelAt(candDirt.above())
                                || !world.canTravelAt(candDirt.above(2))
                                || !world.isPassable(candDirt.above())
                                || !world.isPassable(candDirt.above(2))) {
                            continue;
                        }
                        if (VoxelReach.choosePlacementAim(world, candDirt, SimBlockState.DIRT, false, npcFeet) != null) {
                            placedStepDirt = candDirt;
                            nextLandingBelow = colLanding;
                            break;
                        }
                    }
                    if (placedStepDirt != null) {
                        break;
                    }
                }
                if (placedStepDirt == null) {
                    break;
                }
                if (survivalSupply) {
                    int have = carried.getOrDefault("minecraft:dirt", 0);
                    if (have <= 0) {
                        break;
                    }
                    carried.put("minecraft:dirt", have - 1);
                }
                setWorldBlock(placedStepDirt, SimBlockState.DIRT);
                activeScaffolds.add(placedStepDirt);
                scaffoldsPlaced++;

                VoxelPathfinder.PathResult stepDownPath = VoxelPathfinder.findPath(world, npcFeet, placedStepDirt.above(), 4);
                if (!stepDownPath.reachable()) {
                    // Rollback unreachable step dirt if we can break it legally
                    if (VoxelReach.chooseBreakAim(world, placedStepDirt, npcFeet, true) != null) {
                        setWorldBlock(placedStepDirt, SimBlockState.AIR);
                        activeScaffolds.remove(placedStepDirt);
                        scaffoldsReclaimed++;
                        if (survivalSupply) {
                            carried.merge("minecraft:dirt", 1, Integer::sum);
                        }
                    }
                    break;
                }
                travelDistance += stepDownPath.distance();
                npcFeet = placedStepDirt.above();
                currentLanding = nextLandingBelow;

                // Reclaim the previous step dirt we just stepped off so 2 dirt blocks suffice for any wall height!
                if (prevUnderfoot != null && activeScaffolds.contains(prevUnderfoot)
                        && VoxelReach.chooseBreakAim(world, prevUnderfoot, npcFeet, true) != null) {
                    setWorldBlock(prevUnderfoot, SimBlockState.AIR);
                    activeScaffolds.remove(prevUnderfoot);
                    scaffoldsReclaimed++;
                    if (survivalSupply) {
                        carried.merge("minecraft:dirt", 1, Integer::sum);
                    }
                }
                reclaimReachableOverheadScaffolds(placedStepDirt.x(), placedStepDirt.z(), npcFeet.y() + 2, npcFeet.y() + 5);
            }

            // Re-check final safe drop from current npcFeet to any adjacent column landing <= SAFE_LEDGE_DROP.
            int postStepDirt = currentEscapeDirt();
            SimPos finalLanding = null;
            if (currentLanding != null && (currentLanding.x() != npcFeet.x() || currentLanding.z() != npcFeet.z())) {
                for (SimFace side : SimFace.HORIZONTAL) {
                    SimPos l = findColumnLanding(npcFeet, side);
                    if (l != null && l.y() < npcFeet.y() && npcFeet.y() - l.y() <= SAFE_LEDGE_DROP
                            && (l.equals(world.spawn()) || (l.y() <= world.spawn().y() + 4 && isOpenToSky(l)) || canEscapeChamber(l, postStepDirt))) {
                        if (finalLanding == null || l.y() < finalLanding.y()) {
                            finalLanding = l;
                        }
                    }
                }
            } else if (currentLanding != null && npcFeet.y() - currentLanding.y() <= SAFE_LEDGE_DROP
                    && activeScaffolds.contains(npcFeet.below())) {
                // Standing on the lowest temporary wall step within SAFE_LEDGE_DROP of ground: mine underfoot to land!
                stepDownFromScaffoldIfStandingOnOne();
                if (world.canStand(npcFeet)) {
                    descendedAny = true;
                }
                continue;
            }
            if (finalLanding == null) {
                for (SimFace side : SimFace.HORIZONTAL) {
                    SimPos l = findColumnLanding(npcFeet, side);
                    if (l != null && l.y() < npcFeet.y() && npcFeet.y() - l.y() <= SAFE_LEDGE_DROP
                            && (l.equals(world.spawn()) || (l.y() <= world.spawn().y() + 4 && isOpenToSky(l)) || canEscapeChamber(l, postStepDirt))) {
                        if (finalLanding == null || l.y() < finalLanding.y()) {
                            finalLanding = l;
                        }
                    }
                }
            }
            if (finalLanding == null) {
                break;
            }
            SimPos prevStepDirt = activeScaffolds.contains(npcFeet.below()) ? npcFeet.below() : null;
            int drop = Math.max(1, npcFeet.y() - finalLanding.y());
            npcFeet = finalLanding;
            travelDistance += 1.0 + drop;
            descendedAny = true;

            if (prevStepDirt != null && activeScaffolds.contains(prevStepDirt)
                    && VoxelReach.chooseBreakAim(world, prevStepDirt, npcFeet, true) != null) {
                setWorldBlock(prevStepDirt, SimBlockState.AIR);
                activeScaffolds.remove(prevStepDirt);
                scaffoldsReclaimed++;
                if (survivalSupply) {
                    carried.merge("minecraft:dirt", 1, Integer::sum);
                }
            }
            reclaimReachableOverheadScaffolds(finalLanding.x(), finalLanding.z(), finalLanding.y() + 1, finalLanding.y() + 5);
        }
        return descendedAny;
    }

    private boolean canLegallyDescendFromEdge(SimPos edge, SimPos landing) {
        if (canActuallyDropFromTo(edge, landing)) {
            return true;
        }
        if (survivalSupply && carried.getOrDefault("minecraft:dirt", 0) <= 0) {
            return false;
        }
        return canLegallyDescendFromEdgeWithDirt(edge, landing);
    }

    private boolean hasWallSupportForStepDown(SimPos edge, SimPos landing) {
        int colX = landing.x();
        int colZ = landing.z();
        for (int stepDrop = VoxelPathfinder.MAX_SAFE_DROP; stepDrop >= 1; stepDrop--) {
            SimPos candDirt = new SimPos(colX, edge.y() - 1 - stepDrop, colZ);
            if (!canScaffoldCell(candDirt)
                    || !world.canTravelAt(candDirt.above())
                    || !world.canTravelAt(candDirt.above(2))
                    || !world.isPassable(candDirt.above())
                    || !world.isPassable(candDirt.above(2))) {
                continue;
            }
            for (SimFace f : SimFace.values()) {
                SimPos nb = candDirt.relative(f);
                if (world.inBounds(nb) && world.getBlock(nb).canClickForSupport()) {
                    return true;
                }
            }
        }
        return false;
    }

    private boolean canLegallyDescendFromEdgeWithDirt(SimPos edge, SimPos landing) {
        int colX = landing.x();
        int colZ = landing.z();
        int firstStepY = -1;
        for (int stepDrop = VoxelPathfinder.MAX_SAFE_DROP; stepDrop >= 1; stepDrop--) {
            SimPos candDirt = new SimPos(colX, edge.y() - 1 - stepDrop, colZ);
            if (canScaffoldCell(candDirt)
                    && world.canTravelAt(candDirt.above())
                    && world.canTravelAt(candDirt.above(2))
                    && world.isPassable(candDirt.above())
                    && world.isPassable(candDirt.above(2))
                    && VoxelReach.choosePlacementAim(world, candDirt, SimBlockState.DIRT, false, edge) != null) {
                firstStepY = candDirt.above().y();
                break;
            }
        }
        if (firstStepY < 0) {
            return false;
        }
        // Verify wall continuity down to landing + SAFE_LEDGE_DROP so overhanging eaves over open air don't trap the worker!
        int curY = firstStepY;
        while (curY - landing.y() > SAFE_LEDGE_DROP) {
            SimPos curFeet = new SimPos(colX, curY, colZ);
            boolean supported = false;
            for (SimFace side : SimFace.HORIZONTAL) {
                SimPos adjLanding = findColumnLanding(curFeet, side);
                if (adjLanding != null && adjLanding.y() < curY
                        && (curY - adjLanding.y() <= SAFE_LEDGE_DROP || hasWallSupportForStepDown(curFeet, adjLanding))) {
                    supported = true;
                    break;
                }
            }
            if (!supported) {
                return false;
            }
            curY -= VoxelPathfinder.MAX_SAFE_DROP;
        }
        return true;
    }

    private void reclaimReachableOverheadScaffolds(int colX, int colZ, int fromY, int toY) {
        if (!world.canStand(npcFeet)) {
            return;
        }
        for (int ry = fromY; ry <= toY; ry++) {
            SimPos overhead = new SimPos(colX, ry, colZ);
            if (!activeScaffolds.contains(overhead)) {
                continue;
            }
            if (VoxelReach.chooseBreakAim(world, overhead, npcFeet, true) != null) {
                setWorldBlock(overhead, SimBlockState.AIR);
                activeScaffolds.remove(overhead);
                scaffoldsReclaimed++;
                if (survivalSupply) {
                    carried.merge("minecraft:dirt", 1, Integer::sum);
                }
            }
        }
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
            if (!world.canStand(npcFeet) || VoxelReach.chooseBreakAim(world, underfoot, npcFeet, false) == null) {
                break;
            }
            // Verify there is a walkable floor within SAFE_LEDGE_DROP below before breaking underfoot!
            SimPos landing = null;
            for (int y = underfoot.y(); y >= Math.max(world.areaMin().y(), npcFeet.y() - SAFE_LEDGE_DROP); y--) {
                SimPos candFeet = new SimPos(underfoot.x(), y, underfoot.z());
                SimPos candFloor = candFeet.below();
                if (!world.inBounds(candFloor)) {
                    break;
                }
                if (world.hasWalkableFloor(world.getBlock(candFloor))) {
                    landing = candFeet;
                    break;
                }
                if (!candFeet.equals(underfoot) && !world.isTraversableFoot(candFeet)) {
                    break;
                }
            }
            if (landing == null) {
                break;
            }
            setWorldBlock(underfoot, SimBlockState.AIR);
            activeScaffolds.remove(underfoot);
            scaffoldsReclaimed++;
            if (survivalSupply) {
                carried.merge("minecraft:dirt", 1, Integer::sum);
            }
            travelDistance += Math.max(1, npcFeet.y() - landing.y());
            npcFeet = landing;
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

    private boolean reclaimScaffoldsThreatenedByPlacement(PhaseClusterScheduler.ScheduledTarget step) {
        SimPos target = step.world();
        boolean changed = false;
        if (hasNonScaffoldSupport(target)) {
            for (int dy = 1; dy <= 5; dy++) {
                SimPos below = new SimPos(target.x(), target.y() - dy, target.z());
                if (!world.inBounds(below)) {
                    break;
                }
                if (activeScaffolds.contains(below)) {
                    reclaimScaffoldColumnBeforeCap(below);
                    changed = true;
                    break;
                }
                if (!world.getBlock(below).isPassable()) {
                    break;
                }
            }
        }
        if (activeScaffolds.isEmpty()) {
            return changed;
        }
        VoxelWorldView after = SimConstructionSafety.withHypotheticalPlacement(world, target, step.state());
        Set<Long> checkedCols = new HashSet<>();
        for (SimPos sc : new ArrayList<>(activeScaffolds)) {
            if (!activeScaffolds.contains(sc)) {
                continue;
            }
            long colKey = (((long) sc.x()) << 32) ^ (sc.z() & 0xFFFFFFFFL);
            if (!checkedCols.add(colKey)) {
                continue;
            }
            SimPos topSc = sc;
            while (activeScaffolds.contains(topSc.above())) {
                topSc = topSc.above();
            }
            if (!hasEscapableScaffoldAccess(after, topSc) && hasEscapableScaffoldAccess(world, topSc)) {
                reclaimScaffoldColumnBeforeCap(topSc);
                changed = true;
            }
        }
        return changed;
    }

    private boolean hasEscapableScaffoldAccess(VoxelWorldView view, SimPos sc) {
        SimPos top = sc;
        while (activeScaffolds.contains(top.above())) {
            top = top.above();
        }
        if (view.canStand(top.above())
                && SimConstructionSafety.canEscapeChamber(
                        view, world.spawn(), world.areaMax().y(), activeScaffolds::contains, top.above(), SAFE_LEDGE_DROP)) {
            return true;
        }
        for (SimPos stance : VoxelReach.candidateStances(view, sc, null, 2)) {
            if (!(stance.x() == sc.x() && stance.z() == sc.z())
                    && VoxelReach.chooseBreakAim(view, sc, stance, true) != null
                    && SimConstructionSafety.canEscapeChamber(
                            view, world.spawn(), world.areaMax().y(), activeScaffolds::contains, stance, SAFE_LEDGE_DROP)) {
                return true;
            }
        }
        return false;
    }

    private boolean isRecoverableCoverBlock(SimPos pos, SimBlockState state) {
        if (state == null || state.isAir() || state.isPassable() || state.isDoubleHigh()
                || state.isLight() || state.isCarpet() || state.isFlowerPotOrPotted()
                || state.isGravityBlock() || world.isProtectedFacility(pos)) {
            return false;
        }
        String p = state.path();
        if (p.contains("glass") || p.endsWith("_pane") || p.contains("ice") || p.contains("leaves")
                || state.primaryItemId() == null || state.itemUnits() != 1) {
            return false;
        }
        SimPos above = pos.above();
        if (world.inBounds(above)) {
            SimBlockState up = world.getBlock(above);
            if (!up.isAir() && (up.isGravityBlock() || up.isPairedLower() || up.isLight()
                    || up.isCarpet() || up.isFlowerPotOrPotted())) {
                return false;
            }
        }
        return true;
    }

    /**
     * Survival-legal bounded access reopen (matching {@code ConstructionService.reopenAccess}):
     * when an interior/eave target is sealed behind already-placed recoverable cover blocks (either a 1-block
     * exterior shingle neighbor or a short vertical cover column overhead), legally mine those 1-3 cover blocks
     * into inventory, place {@code step} (plus any co-located ready targets in the same pocket), and re-place
     * the cover blocks in reverse order with verified {@link VoxelReach#choosePlacementAim}.
     */
    private boolean attemptBoundedAccessReopen(PhaseClusterScheduler.ScheduledTarget step, boolean replica) {
        if (reopeningAccess) {
            return false;
        }
        SimPos targetPos = step.world();
        SimBlockState desired = step.state();
        if (!world.getBlock(targetPos).isAir() || desired.isPairedLower() || desired.isUpperHalf()) {
            return false;
        }

        List<List<SimPos>> candidatePlans = new ArrayList<>();
        // Option A: single recoverable neighbor adjacent to targetPos or targetPos.above()
        for (SimPos base : List.of(targetPos, targetPos.above())) {
            for (SimFace dir : SimFace.values()) {
                if (dir == SimFace.DOWN) {
                    continue;
                }
                SimPos cap = base.relative(dir);
                if (cap.equals(targetPos) || !expectedByWorld.containsKey(cap)) {
                    continue;
                }
                if (dir == SimFace.UP && world.inBounds(cap.above()) && !world.getBlock(cap.above()).isPassable()) {
                    continue;
                }
                if (!hasOpenNeighborExcluding(cap, targetPos)) {
                    continue;
                }
                SimBlockState expectedCap = expectedByWorld.get(cap);
                if (ConnectedStateMatcher.matches(world.getBlock(cap), expectedCap)
                        && isRecoverableCoverBlock(cap, expectedCap)) {
                    candidatePlans.add(List.of(cap));
                }
            }
        }
        // Option B: vertical overhead cover column above an adjacent interior floor cell (or targetPos itself)
        List<SimPos> columnBases = new ArrayList<>(5);
        for (SimFace side : SimFace.HORIZONTAL) {
            SimPos adj = targetPos.relative(side);
            if (world.inBounds(adj) && world.isPassable(adj)
                    && world.inBounds(adj.below()) && world.hasWalkableFloor(world.getBlock(adj.below()))) {
                columnBases.add(adj);
            }
        }
        columnBases.add(targetPos);
        for (SimPos colBase : columnBases) {
            List<SimPos> overheadBottomUp = new ArrayList<>(4);
            boolean validColumn = true;
            boolean startedSolid = false;
            for (int dy = 1; dy <= 5; dy++) {
                SimPos up = colBase.above(dy);
                if (!world.inBounds(up)) {
                    validColumn = false;
                    break;
                }
                if (world.getBlock(up).isAir()) {
                    if (startedSolid) {
                        break;
                    }
                    continue;
                }
                startedSolid = true;
                SimBlockState expectedUp = expectedByWorld.get(up);
                if (expectedUp == null || !ConnectedStateMatcher.matches(world.getBlock(up), expectedUp)
                        || !isRecoverableCoverBlock(up, expectedUp)) {
                    validColumn = false;
                    break;
                }
                overheadBottomUp.add(up);
            }
            if (validColumn && !overheadBottomUp.isEmpty() && overheadBottomUp.size() <= 3) {
                SimPos aboveTop = overheadBottomUp.get(overheadBottomUp.size() - 1).above();
                if (world.inBounds(aboveTop) && world.isPassable(aboveTop)) {
                    List<SimPos> topDown = new ArrayList<>(overheadBottomUp);
                    java.util.Collections.reverse(topDown);
                    candidatePlans.add(0, topDown);
                }
            }
        }

        reopeningAccess = true;
        try {
            if (attemptIndoorSoffitCorridorReopen(step, replica)) {
                return true;
            }
            for (List<SimPos> breakOrder : candidatePlans) {
                // Pre-check that the first block can be legally reached & broken right now without destroying anything else
                SimPos firstBreak = breakOrder.get(0);
                if (!canReachToBreakCover(firstBreak)) {
                    continue;
                }
                // Pre-check that once breakOrder is cleared, targetPos survives and has at least 1 valid 2-high placement aim
                Set<SimPos> clearedSet = new HashSet<>(breakOrder);
                VoxelWorldView openedView = new VoxelWorldView() {
                    @Override public boolean inBounds(SimPos p) { return world.inBounds(p); }
                    @Override public boolean canTravelAt(SimPos p) { return world.canTravelAt(p); }
                    @Override public boolean canBuildAt(SimPos p) { return world.canBuildAt(p); }
                    @Override public boolean isProtectedFacility(SimPos p) { return world.isProtectedFacility(p); }
                    @Override public SimBlockState getBlock(SimPos p) {
                        return clearedSet.contains(p) ? SimBlockState.AIR : world.getBlock(p);
                    }
                };
                if (!VoxelReach.canSurviveAt(openedView, targetPos, desired)) {
                    continue;
                }
                if (!hasAnyStandOrScaffoldPlacementAim(openedView, targetPos, desired, replica)
                        || !canRecloseBreakOrderAfterPlacement(breakOrder, targetPos, desired)) {
                    continue;
                }

                // Execute legal break sequence (top-down / outside-in)
                List<SimPos> actuallyBroken = new ArrayList<>(breakOrder.size());
                boolean allBroken = true;
                for (SimPos cap : breakOrder) {
                    if (!navigateToInteractBlock(cap, true)
                            || VoxelReach.chooseBreakAim(world, cap, npcFeet, true) == null) {
                        allBroken = false;
                        break;
                    }
                    SimBlockState prevState = expectedByWorld.get(cap);
                    setWorldBlock(cap, SimBlockState.AIR);
                    if (survivalSupply && prevState.primaryItemId() != null) {
                        carried.merge(prevState.primaryItemId(), 1, Integer::sum);
                    }
                    actuallyBroken.add(cap);
                }

                boolean placedMain = false;
                if (allBroken) {
                    // First try placing directly from the reachable roof/exterior rim (matches FakePlayersWorker)
                    placedMain = attemptEmbodiedPlacement(step);
                    if (!placedMain) {
                        // Only drop into the opened chamber base if non-trapping and dirt is already carried
                        SimPos highestCap = actuallyBroken.get(0);
                        SimPos hatchCol = new SimPos(highestCap.x(), targetPos.y(), highestCap.z());
                        int requiredClimbDirt = Math.max(1, highestCap.y() - hatchCol.y() + 1);
                        if (!hatchCol.equals(targetPos) && world.canStand(hatchCol)
                                && npcFeet.y() > hatchCol.y()
                                && npcFeet.y() - hatchCol.y() <= SAFE_LEDGE_DROP
                                && Math.abs(npcFeet.x() - hatchCol.x()) + Math.abs(npcFeet.z() - hatchCol.z()) <= 2
                                && (!survivalSupply || carried.getOrDefault("minecraft:dirt", 0) >= requiredClimbDirt)
                                && !wouldTrapWorkerInChamber(hatchCol, targetPos, desired)) {
                            boolean clearShaft = true;
                            for (int sy = hatchCol.y(); sy <= npcFeet.y(); sy++) {
                                if (!world.isPassable(new SimPos(hatchCol.x(), sy, hatchCol.z()))) {
                                    clearShaft = false;
                                    break;
                                }
                            }
                            if (clearShaft) {
                                SimPos rimBeforeDrop = npcFeet;
                                travelDistance += (npcFeet.y() - hatchCol.y()) + 1.0;
                                npcFeet = hatchCol;
                                placedMain = attemptEmbodiedPlacement(step);
                                if (placedMain) {
                                    placeColocatedPocketTargets(targetPos);
                                }
                                SimPos lowestCap = actuallyBroken.get(actuallyBroken.size() - 1);
                                if (npcFeet.y() < lowestCap.y() && !(npcFeet.x() == lowestCap.x() && npcFeet.z() == lowestCap.z())) {
                                    SimPos hatchBase = new SimPos(lowestCap.x(), targetPos.y(), lowestCap.z());
                                    if (world.canStand(hatchBase)) {
                                        moveWorkerTo(hatchBase);
                                    }
                                }
                                for (int targetClimbY = lowestCap.y();
                                     targetClimbY <= highestCap.y()
                                             && npcFeet.x() == lowestCap.x()
                                             && npcFeet.z() == lowestCap.z()
                                             && npcFeet.y() <= highestCap.y();
                                     targetClimbY++) {
                                    if (npcFeet.y() < targetClimbY && !pillarUpAtCurrentColumn(targetClimbY)) {
                                        break;
                                    }
                                    int topDirtY = npcFeet.y() - 1;
                                    for (SimFace side : SimFace.HORIZONTAL) {
                                        SimPos rim = npcFeet.relative(side);
                                        if (!world.canStand(rim)) {
                                            rim = rim.above();
                                        }
                                        if (world.canStand(rim) && VoxelPathfinder.findPath(world, npcFeet, rim, 4).reachable()) {
                                            npcFeet = rim;
                                            travelDistance += 1.5;
                                            reclaimExposedScaffoldColumnFromRim(rim, lowestCap.x(), lowestCap.z(), topDirtY);
                                            break;
                                        }
                                    }
                                    if (npcFeet.x() == lowestCap.x() && npcFeet.z() == lowestCap.z()
                                            && world.canStand(rimBeforeDrop)
                                            && VoxelPathfinder.findPath(world, npcFeet, rimBeforeDrop, 6).reachable()) {
                                        npcFeet = rimBeforeDrop;
                                        travelDistance += 2.0;
                                        reclaimExposedScaffoldColumnFromRim(rimBeforeDrop, lowestCap.x(), lowestCap.z(), topDirtY);
                                    }
                                }
                            }
                        }
                    } else {
                        // Opportunistically place any co-located pending targets in the same opened pocket before closing!
                        placeColocatedPocketTargets(targetPos);
                    }
                }

                // Reinstall broken cover blocks in reverse order (bottom-up / inside-out)
                for (int idx = actuallyBroken.size() - 1; idx >= 0; idx--) {
                    SimPos cap = actuallyBroken.get(idx);
                    SimBlockState capState = expectedByWorld.get(cap);
                    if (!reinstallTemporarilyOpenedBlock(cap, capState)) {
                        // Fallback if stance shifted: clean scaffolds and retry reinstall once
                        cleanAllScaffolds();
                        reinstallTemporarilyOpenedBlock(cap, capState);
                    }
                }

                if (placedMain) {
                    return true;
                }
            }
            return false;
        } finally {
            reopeningAccess = false;
        }
    }

    /**
     * Walks a short (<= 5-step) horizontal indoor floor path where feet cells are already passable on a walkable
     * Walks a bounded (<= 32-step) indoor floor/stair path where feet cells are passable on a walkable floor
     * and head cells ({@code feet.above()}, plus {@code stance.above(2)} on 1-block stair step-ups) are
     * recoverable soffit/roof blocks: breaks each blocking soffit block 1m ahead, steps in with full 2-block
     * standing headroom, places {@code step} and any ready co-located attic furnishings, then retreats along
     * the exact reverse path re-installing each soffit block from 1 block away.
     */
    private boolean attemptIndoorSoffitCorridorReopen(PhaseClusterScheduler.ScheduledTarget step, boolean replica) {
        final int maxSoffitTrail = 32;
        SimPos targetPos = step.world();
        SimBlockState desired = step.state();
        int floorFeetY = targetPos.y();
        // Also support upper block of a 2-high stack whose floor is at targetPos.y() - 1
        List<Integer> candidateFeetYs = new ArrayList<>(2);
        candidateFeetYs.add(floorFeetY);
        if (world.inBounds(targetPos.below()) && !world.getBlock(targetPos.below()).isAir()) {
            candidateFeetYs.add(floorFeetY - 1);
        }

        for (int feetY : candidateFeetYs) {
            SimPos goalNeighbor = null;
            List<SimPos> corridorInward = null; // [firstSoffitFeet, ..., innerStanceFeet]

            record Node(SimPos feet, List<SimPos> trail) {}
            java.util.ArrayDeque<Node> q = new java.util.ArrayDeque<>();
            Set<Long> seen = new HashSet<>();
            for (SimFace side : SimFace.HORIZONTAL) {
                SimPos adj = new SimPos(targetPos.x() + side.stepX(), feetY, targetPos.z() + side.stepZ());
                if (adj.equals(targetPos) || !isSoffitTraversableFeet(adj)) {
                    continue;
                }
                VoxelWorldView seedOpened = SimConstructionSafety.withClearedCells(world, Set.of(
                        adj.above(),
                        adj.relative(SimFace.NORTH).above(),
                        adj.relative(SimFace.SOUTH).above(),
                        adj.relative(SimFace.WEST).above(),
                        adj.relative(SimFace.EAST).above()
                ));
                if (choosePlacementAim(seedOpened, targetPos, desired, replica, adj) == null) {
                    continue;
                }
                seen.add(adj.asLong());
                List<SimPos> init = new ArrayList<>();
                init.add(adj);
                q.add(new Node(adj, init));
            }

            while (!q.isEmpty() && corridorInward == null) {
                Node cur = q.removeFirst();
                if (cur.trail.size() > maxSoffitTrail) {
                    continue;
                }
                for (SimFace dir : SimFace.HORIZONTAL) {
                    SimPos flatNext = cur.feet.relative(dir);
                    SimPos downNext = flatNext.below();
                    SimPos upNext = flatNext.above();
                    for (int variant = 0; variant < 3; variant++) {
                        SimPos next = variant == 0 ? flatNext : (variant == 1 ? downNext : upNext);
                        if (next.equals(targetPos)) {
                            continue;
                        }
                        if (variant == 1 && !isRecoverableOrPassableSoffitCell(next.above(2))) {
                            continue;
                        }
                        if (variant == 2 && !isRecoverableOrPassableSoffitCell(cur.feet.above(2))) {
                            continue;
                        }
                        if (world.canStand(next) && isReachableTwoHighEntry(next)) {
                            goalNeighbor = next;
                            List<SimPos> inward = new ArrayList<>(cur.trail);
                            java.util.Collections.reverse(inward);
                            corridorInward = inward;
                            break;
                        }
                        if (cur.trail.size() < maxSoffitTrail && seen.add(next.asLong()) && isSoffitTraversableFeet(next)) {
                            List<SimPos> nextTrail = new ArrayList<>(cur.trail);
                            nextTrail.add(next);
                            q.add(new Node(next, nextTrail));
                        }
                    }
                    if (corridorInward != null) {
                        break;
                    }
                }
            }

            if (corridorInward == null || goalNeighbor == null) {
                continue;
            }
            if (!npcFeet.equals(goalNeighbor) && !moveWorkerTo(goalNeighbor)) {
                if (activeScaffolds.isEmpty()) {
                    continue;
                }
                cleanAllScaffolds();
                if (!moveWorkerTo(goalNeighbor)) {
                    continue;
                }
            }

            // Advance inward along corridorInward: break blocking soffit overhead/ahead, then step 1 block forward!
            List<SimPos> stanceHistory = new ArrayList<>(corridorInward.size() + 1);
            List<List<SimPos>> brokenPerStep = new ArrayList<>(corridorInward.size());
            Set<SimPos> openSoffitCells = new HashSet<>();
            stanceHistory.add(npcFeet);
            boolean reachedInner = true;
            for (SimPos nextFeet : corridorInward) {
                List<SimPos> stepBroken = new ArrayList<>(2);
                if (nextFeet.y() > npcFeet.y()) {
                    SimPos stepUpHead = npcFeet.above(2);
                    if (!world.getBlock(stepUpHead).isAir()) {
                        if (VoxelReach.chooseBreakAim(world, stepUpHead, npcFeet, true) == null) {
                            reachedInner = false;
                            brokenPerStep.add(stepBroken);
                            break;
                        }
                        SimBlockState upExpected = expectedByWorld.get(stepUpHead);
                        setWorldBlock(stepUpHead, SimBlockState.AIR);
                        if (survivalSupply && upExpected != null && upExpected.primaryItemId() != null) {
                            carried.merge(upExpected.primaryItemId(), 1, Integer::sum);
                        }
                        stepBroken.add(stepUpHead);
                        openSoffitCells.add(stepUpHead);
                    }
                } else if (nextFeet.y() < npcFeet.y()) {
                    SimPos stepDownHead = nextFeet.above(2);
                    if (!world.getBlock(stepDownHead).isAir()) {
                        if (VoxelReach.chooseBreakAim(world, stepDownHead, npcFeet, true) == null) {
                            reachedInner = false;
                            brokenPerStep.add(stepBroken);
                            break;
                        }
                        SimBlockState downExpected = expectedByWorld.get(stepDownHead);
                        setWorldBlock(stepDownHead, SimBlockState.AIR);
                        if (survivalSupply && downExpected != null && downExpected.primaryItemId() != null) {
                            carried.merge(downExpected.primaryItemId(), 1, Integer::sum);
                        }
                        stepBroken.add(stepDownHead);
                        openSoffitCells.add(stepDownHead);
                    }
                }
                SimPos headPos = nextFeet.above();
                if (!world.getBlock(headPos).isAir()) {
                    if (VoxelReach.chooseBreakAim(world, headPos, npcFeet, true) == null) {
                        reachedInner = false;
                        brokenPerStep.add(stepBroken);
                        break;
                    }
                    SimBlockState headExpected = expectedByWorld.get(headPos);
                    setWorldBlock(headPos, SimBlockState.AIR);
                    if (survivalSupply && headExpected != null && headExpected.primaryItemId() != null) {
                        carried.merge(headExpected.primaryItemId(), 1, Integer::sum);
                    }
                    stepBroken.add(headPos);
                    openSoffitCells.add(headPos);
                }
                VoxelPathfinder.PathResult oneStep = VoxelPathfinder.findPath(world, npcFeet, nextFeet, 4);
                if (!oneStep.reachable()) {
                    brokenPerStep.add(stepBroken);
                    reachedInner = false;
                    break;
                }
                brokenPerStep.add(stepBroken);
                npcFeet = nextFeet;
                travelDistance += oneStep.distance();
                stanceHistory.add(npcFeet);
            }

            Set<SimPos> protectedCorridorCells = new HashSet<>(openSoffitCells);
            protectedCorridorCells.add(goalNeighbor);
            protectedCorridorCells.add(goalNeighbor.above());
            for (SimPos cf : corridorInward) {
                protectedCorridorCells.add(cf);
                protectedCorridorCells.add(cf.above());
            }

            boolean placedMain = false;
            if (reachedInner && world.canStand(npcFeet)) {
                VoxelReach.AimHit aim = choosePlacementAim(world, targetPos, desired, replica, npcFeet);
                if (aim != null && !wouldTrapWorkerInChamber(npcFeet, targetPos, desired)) {
                    placedMain = commitPlacement(step, aim);
                }
                if (placedMain) {
                    placeColocatedPocketTargets(targetPos, protectedCorridorCells);
                }
            }

            // Retreat outward in exact reverse order, placing ready corridor-adjacent furnishings before closing each soffit!
            for (int i = brokenPerStep.size() - 1; i >= 0; i--) {
                if (placedMain && world.canStand(npcFeet)) {
                    placeColocatedPocketTargets(npcFeet, protectedCorridorCells);
                }
                SimPos retreatStance = stanceHistory.get(i);
                if (!npcFeet.equals(retreatStance)) {
                    VoxelPathfinder.PathResult backStep = VoxelPathfinder.findPath(world, npcFeet, retreatStance, 6);
                    if (backStep.reachable()) {
                        npcFeet = retreatStance;
                        travelDistance += backStep.distance();
                    } else {
                        moveWorkerTo(retreatStance);
                    }
                }
                SimPos vacatedFeet = stanceHistory.get(i + 1);
                protectedCorridorCells.remove(vacatedFeet);
                if (!openSoffitCells.contains(vacatedFeet.above())) {
                    protectedCorridorCells.remove(vacatedFeet.above());
                }
                if (placedMain && world.canStand(npcFeet)) {
                    placeColocatedPocketTargets(npcFeet, protectedCorridorCells);
                }
                List<SimPos> stepBroken = brokenPerStep.get(i);
                for (int b = stepBroken.size() - 1; b >= 0; b--) {
                    SimPos headPos = stepBroken.get(b);
                    if (headPos != null && world.getBlock(headPos).isAir()) {
                        SimBlockState headExpected = expectedByWorld.get(headPos);
                        if (headExpected != null) {
                            reinstallTemporarilyOpenedBlock(headPos, headExpected);
                        }
                    }
                    openSoffitCells.remove(headPos);
                    protectedCorridorCells.remove(headPos);
                }
            }

            if (placedMain) {
                return true;
            }
        }
        return false;
    }

    private boolean isReachableTwoHighEntry(SimPos feet) {
        if (feet.equals(npcFeet) || feet.equals(world.spawn())) {
            return true;
        }
        if (VoxelPathfinder.findPath(world, npcFeet, feet, VoxelPathfinder.MAX_STEPS).reachable()) {
            return true;
        }
        return world.canStand(world.spawn())
                && VoxelPathfinder.findPath(world, world.spawn(), feet, VoxelPathfinder.MAX_STEPS).reachable();
    }

    private boolean isRecoverableOrPassableSoffitCell(SimPos cell) {
        if (!world.canTravelAt(cell)) {
            return false;
        }
        if (world.isPassable(cell)) {
            return true;
        }
        SimBlockState expected = expectedByWorld.get(cell);
        return expected != null
                && ConnectedStateMatcher.matches(world.getBlock(cell), expected)
                && isRecoverableCoverBlock(cell, expected);
    }

    private boolean isSoffitTraversableFeet(SimPos feet) {
        if (!world.canTravelAt(feet) || !world.canTravelAt(feet.above()) || !world.inBounds(feet.below())) {
            return false;
        }
        if (!world.hasWalkableFloor(world.getBlock(feet.below())) || !world.isPassable(feet)) {
            return false;
        }
        return isRecoverableOrPassableSoffitCell(feet.above());
    }

    private boolean hasOpenNeighborExcluding(SimPos cell, SimPos excluded) {
        for (SimFace f : SimFace.values()) {
            SimPos nb = cell.relative(f);
            if (!nb.equals(excluded) && world.inBounds(nb) && world.getBlock(nb).isPassable()) {
                return true;
            }
        }
        return false;
    }

    private boolean hasAnyStandOrScaffoldPlacementAim(VoxelWorldView view, SimPos pos,
                                                      SimBlockState desired, boolean replica) {
        return SimConstructionSafety.hasStandOrScaffoldPlacementAim(
                view, pos, nativePlacementState(desired), replica, world.areaMin().y(), world.areaMax().y()
        );
    }

    private boolean canRecloseBreakOrderAfterPlacement(List<SimPos> breakOrder, SimPos targetPos, SimBlockState desired) {
        return SimConstructionSafety.canRecloseBreakOrder(
                world, breakOrder, expectedByWorld::get, targetPos, desired, world.areaMin().y(), world.areaMax().y()
        );
    }

    private boolean canReachToBreakCover(SimPos cap) {
        if (world.canStand(npcFeet) && VoxelReach.chooseBreakAim(world, cap, npcFeet, true) != null) {
            return true;
        }
        for (SimPos st : VoxelReach.candidateStances(world, cap, world.standPoint(npcFeet), 3)) {
            if (VoxelReach.chooseBreakAim(world, cap, st, true) != null) {
                return true;
            }
        }
        return true; // scaffold fallback in navigateToInteractBlock may still reach exterior eave
    }

    private void placeColocatedPocketTargets(SimPos anchor) {
        placeColocatedPocketTargets(anchor, Set.of());
    }

    private void placeColocatedPocketTargets(SimPos anchor, Set<SimPos> openSoffitCells) {
        boolean progress = true;
        while (progress) {
            progress = false;
            int limit = Math.min(activeQueue.size(), cursor + 256);
            List<Integer> candidateIndices = new ArrayList<>();
            for (int i = cursor + 1; i < limit; i++) {
                PhaseClusterScheduler.ScheduledTarget cand = activeQueue.get(i);
                if (isRecloseStep(cand)) {
                    break;
                }
                if (cand.world().distManhattan(anchor) > 3
                        || openSoffitCells.contains(cand.world())
                        || cand.state().isPairedLower() || cand.state().isUpperHalf()
                        || !world.getBlock(cand.world()).isAir()) {
                    continue;
                }
                candidateIndices.add(i);
            }
            candidateIndices.sort(Comparator.comparingInt(i -> activeQueue.get(i).world().y()));
            for (int idx : candidateIndices) {
                PhaseClusterScheduler.ScheduledTarget cand = activeQueue.get(idx);
                String item = cand.state().primaryItemId();
                String pot = cand.state().pottedPlantItemId();
                if (survivalSupply && item != null && carried.getOrDefault(item, 0) < cand.state().itemUnits()) {
                    continue;
                }
                if (survivalSupply && pot != null && carried.getOrDefault(pot, 0) < 1) {
                    continue;
                }
                if (!VoxelReach.canSurviveAt(world, cand.world(), cand.state())) {
                    continue;
                }
                if (wouldSealOrBuryUnplacedNeighbor(cand.world(), cand.state(), true)) {
                    continue;
                }
                if (world.canStand(npcFeet)) {
                    VoxelReach.AimHit aim = choosePlacementAim(world, cand.world(), cand.state(), this.replicaBlueprint, npcFeet);
                    if (aim != null && !wouldTrapWorkerInChamber(npcFeet, cand.world(), cand.state())
                            && commitPlacement(cand, aim)) {
                        activeQueue.remove(idx);
                        progress = true;
                        break;
                    }
                }
            }
        }
    }

    private boolean reinstallTemporarilyOpenedBlock(SimPos capPos, SimBlockState capState) {
        if (!world.getBlock(capPos).isAir()) {
            return ConnectedStateMatcher.matches(world.getBlock(capPos), capState);
        }
        PhaseClusterScheduler.ScheduledTarget reinstallStep = new PhaseClusterScheduler.ScheduledTarget(
                -1, capPos, capPos, capState,
                new StepContract(BuildPhase.ROOF, RECLOSE_CLUSTER_ID, false)
        );
        int prevPlaced = placedBlocks;
        int prevRoofCount = placedByPhase.getOrDefault(BuildPhase.ROOF, 0);
        boolean ok = false;
        if (world.canStand(npcFeet)) {
            VoxelReach.AimHit directAim = choosePlacementAim(world, capPos, capState, this.replicaBlueprint, npcFeet);
            if (directAim != null && !wouldTrapWorkerInChamber(npcFeet, capPos, capState)
                    && (!survivalSupply || capState.primaryItemId() == null
                        || carried.getOrDefault(capState.primaryItemId(), 0) >= capState.itemUnits())) {
                ok = commitPlacement(reinstallStep, directAim);
            }
        }
        if (!ok) {
            ok = attemptEmbodiedPlacement(reinstallStep);
        }
        if (ok) {
            // Restore net placedBlocks counter so temporary reopen+reclose never inflates placed_blocks!
            placedBlocks = prevPlaced;
            placedByPhase.put(BuildPhase.ROOF, prevRoofCount);
        }
        return ok;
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
                    && canEscapeChamberWithoutColumn(npcFeet, colX, colZ)
                    && VoxelReach.chooseBreakAim(world, highest, npcFeet, true) != null) {
                reclaimExposedScaffoldColumnFromRim(npcFeet, colX, colZ, highest.y());
                continue;
            }
            List<SimPos> rimStances = new ArrayList<>();
            for (SimPos stance : VoxelReach.candidateStances(world, highest, world.standPoint(npcFeet), 3)) {
                if (!(stance.x() == colX && stance.z() == colZ)
                        && canEscapeChamberWithoutColumn(stance, colX, colZ)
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

    private boolean canEscapeChamberWithoutColumn(SimPos startFeet, int colX, int colZ) {
        if (startFeet.equals(world.spawn())) {
            return true;
        }
        if (startFeet.y() <= world.spawn().y() + 2 && isOpenToSky(startFeet)) {
            return true;
        }
        List<SimPos> removed = new ArrayList<>();
        for (SimPos sc : activeScaffolds) {
            if (sc.x() == colX && sc.z() == colZ) {
                removed.add(sc);
            }
        }
        for (SimPos sc : removed) {
            activeScaffolds.remove(sc);
            world.setBlock(sc, SimBlockState.AIR);
        }
        try {
            for (SimFace side : SimFace.HORIZONTAL) {
                SimPos l = findColumnLanding(startFeet, side);
                if (l != null && l.y() < startFeet.y() && startFeet.y() - l.y() <= SAFE_LEDGE_DROP
                        && (l.equals(world.spawn()) || (l.y() <= world.spawn().y() + 4 && isOpenToSky(l)))) {
                    return true;
                }
            }
            return canEscapeChamber(startFeet, currentEscapeDirt());
        } finally {
            for (SimPos sc : removed) {
                world.setBlock(sc, SimBlockState.DIRT);
                activeScaffolds.add(sc);
            }
        }
    }

    private void reclaimExposedScaffoldColumnFromRim(SimPos rimStance, int colX, int colZ, int topY) {
        if (!world.canStand(rimStance) || (rimStance.x() == colX && rimStance.z() == colZ)
                || !canEscapeChamberWithoutColumn(rimStance, colX, colZ)) {
            return;
        }
        for (int y = topY; y >= topY - 5; y--) {
            SimPos sc = new SimPos(colX, y, colZ);
            if (!activeScaffolds.contains(sc)) {
                continue;
            }
            if (VoxelReach.chooseBreakAim(world, sc, rimStance, true) != null) {
                setWorldBlock(sc, SimBlockState.AIR);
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
            int stopY = canEscapeChamber(baseFeet, currentEscapeDirt()) ? minY : targetCell.y();
            while (activeScaffolds.contains(npcFeet.below()) && npcFeet.below().y() >= stopY) {
                SimPos underfoot = npcFeet.below();
                if (!world.canStand(npcFeet) || VoxelReach.chooseBreakAim(world, underfoot, npcFeet, false) == null) {
                    break;
                }
                setWorldBlock(underfoot, SimBlockState.AIR);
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
                    if (!canEscapeChamberWithoutColumn(rim, targetCell.x(), targetCell.z())) {
                        continue;
                    }
                    VoxelPathfinder.PathResult stepRim = VoxelPathfinder.findPath(world, npcFeet, rim, 4);
                    if (stepRim.reachable()) {
                        npcFeet = rim;
                        travelDistance += stepRim.distance();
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
            if (npcFeet.equals(scPos.above())
                    && world.canStand(npcFeet)
                    && VoxelReach.chooseBreakAim(world, scPos, npcFeet, false) != null) {
                setWorldBlock(scPos, SimBlockState.AIR);
                activeScaffolds.remove(scPos);
                scaffoldsReclaimed++;
                if (survivalSupply) {
                    carried.merge("minecraft:dirt", 1, Integer::sum);
                }
                npcFeet = scPos;
                travelDistance += 1.0;
            } else if (navigateToInteractBlock(scPos, true)
                    && VoxelReach.chooseBreakAim(world, scPos, npcFeet, true) != null) {
                setWorldBlock(scPos, SimBlockState.AIR);
                activeScaffolds.remove(scPos);
                scaffoldsReclaimed++;
                if (survivalSupply) {
                    carried.merge("minecraft:dirt", 1, Integer::sum);
                }
            }
        }
    }

    private boolean wouldSeverRoofEscape(SimPos feet, SimPos removingScaffold) {
        if (feet.equals(removingScaffold.above())
                || feet.y() <= world.spawn().y() + ROOF_ESCAPE_SAFE_DROP
                || activeScaffolds.contains(removingScaffold.above())
                || !activeScaffolds.contains(removingScaffold.below())
                || !world.canStand(removingScaffold.above())) {
            return false;
        }
        return !SimConstructionSafety.canEscapeChamber(
                world,
                world.spawn(),
                world.areaMax().y(),
                sp -> !sp.equals(removingScaffold) && activeScaffolds.contains(sp),
                feet,
                ROOF_ESCAPE_SAFE_DROP
        );
    }

    private void cleanAllScaffolds() {
        if (cleaningScaffolds) {
            return;
        }
        cleaningScaffolds = true;
        try {
            stepDownFromScaffoldIfStandingOnOne();
            if (activeScaffolds.isEmpty()) {
                return;
            }
            boolean movedToSpawn = false;
            int guard = activeScaffolds.size() * 4 + 24;
            while (!activeScaffolds.isEmpty() && guard-- > 0) {
                stepDownFromScaffoldIfStandingOnOne();
                if (activeScaffolds.isEmpty()) {
                    break;
                }
                // Pass 1: step onto any reachable scaffold tip or break any scaffold reachable in ONE multi-goal search!
                List<SimPos> ordered = new ArrayList<>(activeScaffolds);
                ordered.sort(Comparator.comparingInt(SimPos::y).reversed());
                boolean brokeImmediate = false;
                for (SimPos sc : ordered) {
                    if (world.canStand(npcFeet)
                            && VoxelReach.chooseBreakAim(world, sc, npcFeet, true) != null
                            && !wouldSeverRoofEscape(npcFeet, sc)) {
                        setWorldBlock(sc, SimBlockState.AIR);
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
                    for (SimPos stance : VoxelReach.candidateStances(world, sc, null, 3)) {
                        if (!targetByStance.containsKey(stance.asLong())
                                && VoxelReach.chooseBreakAim(world, sc, stance, true) != null
                                && !wouldSeverRoofEscape(stance, sc)
                                && (stance.equals(world.spawn()) || (stance.y() <= world.spawn().y() + 2 && isOpenToSky(stance)) || canEscapeChamber(stance, currentEscapeDirt()))) {
                            targetByStance.put(stance.asLong(), sc);
                            breakStances.add(stance);
                        }
                    }
                }
                if (!breakStances.isEmpty() && moveWorkerToAny(breakStances, ordered.get(0))) {
                    SimPos hitSc = targetByStance.get(npcFeet.asLong());
                    if (hitSc != null && VoxelReach.chooseBreakAim(world, hitSc, npcFeet, true) != null
                            && activeScaffolds.remove(hitSc)) {
                        setWorldBlock(hitSc, SimBlockState.AIR);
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
                    if (!activeScaffolds.contains(sc)) {
                        continue;
                    }
                    SimPos lowestInCol = sc;
                    while (activeScaffolds.contains(lowestInCol.below())) {
                        lowestInCol = lowestInCol.below();
                    }
                    boolean floatingFragment = world.getBlock(lowestInCol.below()).isAir();
                    if (navigateToInteractBlock(sc, true, floatingFragment)
                            && VoxelReach.chooseBreakAim(world, sc, npcFeet, true) != null) {
                        setWorldBlock(sc, SimBlockState.AIR);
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
        boolean reclaimedAny = false;
        // If bottom of scaffold column rests on ground/floor, mine its bottom 2 blocks with verified reach/LOS
        // so the worker has 2-block standing headroom to step inside (colX, minScY, colZ)!
        SimPos belowMin = new SimPos(colX, minScY - 1, colZ);
        if (world.inBounds(belowMin) && world.hasWalkableFloor(world.getBlock(belowMin))) {
            for (int dy = 0; dy <= 3; dy++) {
                SimPos cut = new SimPos(colX, minScY + dy, colZ);
                if (!activeScaffolds.contains(cut)) {
                    continue;
                }
                if ((navigateToBreakWithoutNewScaffold(cut) || (dy == 0 && navigateToInteractBlock(cut, true)))
                        && VoxelReach.chooseBreakAim(world, cut, npcFeet, true) != null) {
                    setWorldBlock(cut, SimBlockState.AIR);
                    activeScaffolds.remove(cut);
                    scaffoldsReclaimed++;
                    reclaimedAny = true;
                    if (survivalSupply) {
                        carried.merge("minecraft:dirt", 1, Integer::sum);
                    }
                } else if (dy <= 1) {
                    return reclaimedAny;
                } else {
                    break;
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
                return reclaimedAny;
            }
        }
        if (base == null) {
            return reclaimedAny;
        }
        int airGapRise = Math.max(0, (minScY - 2) - base.y());
        if (!ensureScaffoldDirt(airGapRise) || !moveWorkerTo(base)) {
            return reclaimedAny;
        }
        while (npcFeet.y() <= maxScY - 2) {
            for (int clearY = npcFeet.y() + 2; clearY <= Math.min(maxScY, npcFeet.y() + 5); clearY++) {
                SimPos overhead = new SimPos(colX, clearY, colZ);
                if (!activeScaffolds.contains(overhead)) {
                    continue;
                }
                if (VoxelReach.chooseBreakAim(world, overhead, npcFeet, true) != null) {
                    setWorldBlock(overhead, SimBlockState.AIR);
                    activeScaffolds.remove(overhead);
                    scaffoldsReclaimed++;
                    reclaimedAny = true;
                    if (survivalSupply) {
                        carried.merge("minecraft:dirt", 1, Integer::sum);
                    }
                } else {
                    break;
                }
            }
            boolean anyRemainingAbove = false;
            for (int y = npcFeet.y() + 2; y <= maxScY; y++) {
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
        for (int clearY = npcFeet.y() + 2; clearY <= Math.min(maxScY, npcFeet.y() + 5); clearY++) {
            SimPos overhead = new SimPos(colX, clearY, colZ);
            if (!activeScaffolds.contains(overhead)) {
                continue;
            }
            if (VoxelReach.chooseBreakAim(world, overhead, npcFeet, true) != null) {
                setWorldBlock(overhead, SimBlockState.AIR);
                activeScaffolds.remove(overhead);
                scaffoldsReclaimed++;
                reclaimedAny = true;
                if (survivalSupply) {
                    carried.merge("minecraft:dirt", 1, Integer::sum);
                }
            } else {
                break;
            }
        }
        stepDownFromScaffoldIfStandingOnOne();
        return reclaimedAny || !activeScaffolds.contains(new SimPos(colX, maxScY, colZ));
    }

    private boolean navigateToBreakWithoutNewScaffold(SimPos targetPos) {
        if (world.canStand(npcFeet)
                && VoxelReach.chooseBreakAim(world, targetPos, npcFeet, true) != null) {
            return true;
        }
        List<SimPos> stances = VoxelReach.candidateStances(world, targetPos, world.standPoint(npcFeet), 3);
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
        setWorldBlock(targetPos, SimBlockState.AIR);
        if (prev.isDoubleHigh()) {
            SimPos other = prev.isUpperHalf() ? targetPos.below() : targetPos.above();
            if (world.getBlock(other).id().equals(prev.id())) {
                setWorldBlock(other, SimBlockState.AIR);
            }
        }
        return true;
    }

    private boolean navigateToInteractBlock(SimPos targetPos, boolean forbidUnderfoot) {
        return navigateToInteractBlock(targetPos, forbidUnderfoot, true);
    }

    private boolean navigateToInteractBlock(SimPos targetPos, boolean forbidUnderfoot, boolean allowScaffold) {
        if (world.canStand(npcFeet)
                && VoxelReach.chooseBreakAim(world, targetPos, npcFeet, forbidUnderfoot) != null) {
            return true;
        }
        List<SimPos> stances = VoxelReach.candidateStances(world, targetPos, world.standPoint(npcFeet), 3);
        List<SimPos> validStances = new ArrayList<>(stances.size());
        for (SimPos stance : stances) {
            if (VoxelReach.chooseBreakAim(world, targetPos, stance, forbidUnderfoot) != null) {
                validStances.add(stance);
            }
        }
        if (!validStances.isEmpty() && moveWorkerToAny(validStances, targetPos)) {
            return true;
        }
        if (!allowScaffold) {
            return false;
        }
        if (!validStances.isEmpty()) {
            List<SimConstructionSafety.EaveScaffoldRoute> eaveRoutes =
                    SimConstructionSafety.findEavePlatformScaffoldRoutes(
                            world, npcFeet, validStances, targetPos,
                            world.areaMin().y(), world.areaMax().y(), this::canScaffoldCell
                    );
            for (SimConstructionSafety.EaveScaffoldRoute route : eaveRoutes) {
                if (ensureScaffoldDirt(route.rise())
                        && (npcFeet.equals(route.base()) || moveWorkerTo(route.base()))
                        && pillarUpAtCurrentColumn(route.workY())) {
                    VoxelPathfinder.PathResult stepEave = VoxelPathfinder.findPath(world, npcFeet, route.eaveFeet(), 4);
                    if (stepEave.reachable()) {
                        npcFeet = route.eaveFeet();
                        travelDistance += stepEave.distance();
                        reclaimExposedScaffoldColumnFromRim(npcFeet, route.base().x(), route.base().z(), route.workY() - 1);
                        if (moveWorkerToAny(validStances, targetPos)
                                && VoxelReach.chooseBreakAim(world, targetPos, npcFeet, forbidUnderfoot) != null) {
                            return true;
                        }
                    }
                }
            }
        }
        int maxWorkY = Math.min(world.areaMax().y() - 1, targetPos.y() + 2);
        for (int dx = -VoxelReach.STANCE_RADIUS; dx <= VoxelReach.STANCE_RADIUS; dx++) {
            for (int dz = -VoxelReach.STANCE_RADIUS; dz <= VoxelReach.STANCE_RADIUS; dz++) {
                if ((dx == 0 && dz == 0) || dx * dx + dz * dz > 18) {
                    continue;
                }
                int bx = targetPos.x() + dx;
                int bz = targetPos.z() + dz;
                for (int by = targetPos.y(); by >= world.areaMin().y(); by--) {
                    SimPos base = new SimPos(bx, by, bz);
                    if (!world.canStand(base)
                            || world.standY(base) < base.y() - 0.125
                            || world.isProtectedFacility(base.below())
                            || !world.getBlock(base.below()).canClickForSupport()) {
                        continue;
                    }
                    for (int workY = by + 1; workY <= maxWorkY; workY++) {
                        if (!canScaffoldCell(new SimPos(bx, workY - 1, bz))) {
                            break;
                        }
                        SimPos topFeet = new SimPos(bx, workY, bz);
                        if (!world.canTravelAt(topFeet) || !world.canTravelAt(topFeet.above())
                                || !world.getBlock(topFeet).isAir()
                                || !world.getBlock(topFeet.above()).isAir()) {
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

    public String firstVerificationMismatch() {
        if (!activeScaffolds.isEmpty()) {
            return "active_scaffolds=" + activeScaffolds;
        }
        for (Map.Entry<SimPos, SimBlockState> entry : expectedByWorld.entrySet()) {
            SimBlockState actual = world.getBlock(entry.getKey());
            if (!ConnectedStateMatcher.matches(actual, entry.getValue())) {
                return "pos=" + entry.getKey() + " actual=" + actual + " expected=" + entry.getValue();
            }
        }
        return null;
    }

    public boolean verifyAllTargets() {
        return firstVerificationMismatch() == null;
    }

    public boolean verifyPhasesComplete(Set<BuildPhase> phases) {
        for (PhaseClusterScheduler.ScheduledTarget pending : deferredShortageQueue) {
            if (!pending.contract().deferOnShortage() && phases.contains(pending.contract().phase())) {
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
