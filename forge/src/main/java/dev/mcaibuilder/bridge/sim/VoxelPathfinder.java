package dev.mcaibuilder.bridge.sim;

import java.lang.ref.WeakReference;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.function.Predicate;

/**
 * Pure 3D Voxel A* Pathfinder over {@link VoxelWorldView} supporting up to {@link #MAX_STEPS} (512) steps,
 * stairs, bottom slabs (0.5 step), hand-openable doors, 1-block jumps, and safe 1–3 block descents.
 * Strictly requires 2-block standing headroom matching {@code FakePlayersWorker}.
 */
public final class VoxelPathfinder {
    public static final int MAX_STEPS = 512;
    public static final int MAX_EXPANDED_NODES = 16_384;
    public static final int MAX_SAFE_DROP = 3;

    private static final int[] DX = {0, 0, -1, 1};
    private static final int[] DZ = {-1, 1, 0, 0};

    private VoxelPathfinder() {}

    public record PathResult(boolean reachable, List<SimPos> waypoints, double distance) {
        public static final PathResult UNREACHABLE = new PathResult(false, List.of(), 0.0);

        public int steps() {
            return Math.max(0, waypoints.size() - 1);
        }
    }

    public record MultiGoalResult(boolean reachable, SimPos goal, List<SimPos> waypoints, double distance) {
        public static final MultiGoalResult UNREACHABLE = new MultiGoalResult(false, null, List.of(), 0.0);
    }

    private static final double EPSILON = 1e-6;
    private static final int ISLAND_BUDGET = 64;
    private static final int CORRIDOR_LOOKAHEAD = 64;
    private static final double CORRIDOR_HALF_WIDTH = 0.38;
    private static final double FLOOR_TOLERANCE = 0.02;
    private static final double COS_MAX_SPRINT_TURN_SQ = 0.6427876096865393 * 0.6427876096865393; // cos^2(50 deg)
    private static final byte OPEN = 1;
    private static final byte SETTLED = 2;
    private static final ThreadLocal<SearchScratch> SCRATCH_POOL = ThreadLocal.withInitial(SearchScratch::new);
    private static final ThreadLocal<FieldCache> FIELD_CACHE = new ThreadLocal<>();

    private static SearchScratch acquireScratch() {
        SearchScratch scratch = SCRATCH_POOL.get();
        if (scratch.inUse) {
            SearchScratch fallback = new SearchScratch();
            fallback.inUse = true;
            return fallback;
        }
        scratch.inUse = true;
        return scratch;
    }

    public static PathResult findPath(VoxelWorldView world, SimPos start, SimPos goal) {
        return findPath(world, start, goal, MAX_STEPS);
    }

    public static PathResult findPath(VoxelWorldView world, SimPos start, SimPos goal, int maxSteps) {
        if (start == null || goal == null) {
            return PathResult.UNREACHABLE;
        }
        if (start.equals(goal)) {
            return world.canStand(goal) || world.canTraverse(goal)
                    ? new PathResult(true, List.of(start), 0.0)
                    : PathResult.UNREACHABLE;
        }
        int stepCap = Math.max(1, Math.min(maxSteps, MAX_STEPS));
        if (!withinStepBudget(start, goal, stepCap) || !world.canStand(goal)) {
            return PathResult.UNREACHABLE;
        }
        SearchScratch search = acquireScratch();
        try {
            search.goals.clear();
            search.addGoal(goal, world.standY(goal));
            int slot = search(world, start, stepCap, MAX_EXPANDED_NODES, -1, false, search);
            if (slot < 0) {
                return PathResult.UNREACHABLE;
            }
            List<SimPos> path = pathToSlot(search.keys, search.parentSlot, search.stepCount[slot], slot);
            return new PathResult(true, path, walkedDistance(world, path));
        } finally {
            search.inUse = false;
        }
    }

    public static MultiGoalResult findPathToAny(VoxelWorldView world, SimPos start, List<SimPos> goals,
                                                SimPos targetCenter, int maxSteps) {
        if (start == null || goals == null || goals.isEmpty()) {
            return MultiGoalResult.UNREACHABLE;
        }
        int stepCap = Math.max(1, Math.min(maxSteps, MAX_STEPS));
        SearchScratch search = acquireScratch();
        try {
            search.goals.clear();
            for (SimPos goal : goals) {
                if (goal == null || !withinStepBudget(start, goal, stepCap) || !world.canStand(goal)) {
                    continue;
                }
                if (start.equals(goal)) {
                    return new MultiGoalResult(true, goal, List.of(start), 0.0);
                }
                search.addGoal(goal, world.standY(goal));
            }
            if (search.goals.size == 0 || isIsolatedTargetIsland(world, start, search)) {
                return MultiGoalResult.UNREACHABLE;
            }
            int slot = search(world, start, stepCap, MAX_EXPANDED_NODES, -1, false, search);
            if (slot < 0) {
                return MultiGoalResult.UNREACHABLE;
            }
            List<SimPos> path = pathToSlot(search.keys, search.parentSlot, search.stepCount[slot], slot);
            return new MultiGoalResult(true, path.get(path.size() - 1), path, walkedDistance(world, path));
        } finally {
            search.inUse = false;
        }
    }

    /**
     * An immutable snapshot of the settled standing positions in a bounded search.
     * Door cells can appear in a path as transit cells.
     */
    public static final class LocalDistanceField {
        private final SimPos origin;
        private final PositionIndex positions;
        private final long[] keys;
        private final double[] costs;
        private final int[] parents;
        private final int[] steps;

        private LocalDistanceField(VoxelWorldView world, SimPos origin, SearchScratch search) {
            this.origin = origin;
            int count = search != null ? search.count : 0;
            int settledCount = search != null ? search.settledCount : 0;
            this.positions = new PositionIndex(settledCount);
            keys = count == 0 ? new long[0] : Arrays.copyOf(search.keys, count);
            costs = count == 0 ? new double[0] : Arrays.copyOf(search.gScore, count);
            parents = count == 0 ? new int[0] : Arrays.copyOf(search.parentSlot, count);
            steps = count == 0 ? new int[0] : Arrays.copyOf(search.stepCount, count);
            for (int idx = 0; idx < settledCount; idx++) {
                int i = search.settled[idx];
                if (i != 0 && !world.canStand(unpack(keys[i]))) {
                    continue;
                }
                int cell = positions.slot(keys[i]);
                int previous = positions.values[cell];
                if (previous < 0 || costs[i] < costs[previous]) {
                    positions.values[cell] = i;
                }
            }
        }

        public SimPos origin() {
            return origin;
        }

        public boolean isReachable(SimPos pos) {
            return label(pos) >= 0;
        }

        public double costTo(SimPos pos) {
            int slot = label(pos);
            return slot < 0 ? Double.POSITIVE_INFINITY : costs[slot];
        }

        public int stepsTo(SimPos pos) {
            int slot = label(pos);
            return slot < 0 ? -1 : steps[slot];
        }

        public int reachableCount() {
            return positions.size;
        }

        public List<SimPos> pathTo(SimPos goal) {
            int slot = label(goal);
            return slot < 0 ? List.of() : pathToSlot(keys, parents, steps[slot], slot);
        }

        private int label(SimPos pos) {
            return pos == null ? -1 : positions.get(pos.asLong());
        }
    }

    public static LocalDistanceField computeLocalDistanceField(VoxelWorldView world, SimPos start,
                                                                int maxManhattanRadius) {
        int steps = (int) Math.min(MAX_STEPS, Math.max(0L, (long) maxManhattanRadius * 3));
        return computeLocalDistanceField(world, start, maxManhattanRadius, steps, 4096);
    }

    public static LocalDistanceField computeLocalDistanceField(VoxelWorldView world, SimPos start,
                                                                int maxManhattanRadius, int maxSteps,
                                                                int maxExpandedNodes) {
        if (start == null || maxManhattanRadius < 0 || !(world.canStand(start) || world.canTraverse(start))) {
            return new LocalDistanceField(world, start, null);
        }
        SearchScratch search = acquireScratch();
        try {
            search.goals.clear();
            search(world, start, Math.max(0, Math.min(maxSteps, MAX_STEPS)), Math.max(1, maxExpandedNodes),
                    maxManhattanRadius, false, search);
            return new LocalDistanceField(world, start, search);
        } finally {
            search.inUse = false;
        }
    }

    /**
     * Reuses the most recent matching field on this thread. The caller must advance
     * {@code worldEpoch} after changing blocks, travel permissions or standing heights.
     */
    public static LocalDistanceField computeLocalDistanceField(VoxelWorldView world, SimPos start,
                                                                int maxManhattanRadius, int maxSteps,
                                                                int maxExpandedNodes, long worldEpoch) {
        FieldCache cached = FIELD_CACHE.get();
        if (cached != null && cached.world.get() == world && cached.epoch == worldEpoch
                && cached.radius == maxManhattanRadius && cached.maxSteps == maxSteps
                && cached.maxExpanded == maxExpandedNodes && java.util.Objects.equals(cached.field.origin(), start)) {
            return cached.field;
        }
        LocalDistanceField field = computeLocalDistanceField(world, start, maxManhattanRadius, maxSteps, maxExpandedNodes);
        FIELD_CACHE.set(new FieldCache(new WeakReference<>(world), worldEpoch, maxManhattanRadius,
                maxSteps, maxExpandedNodes, field));
        return field;
    }

    private record FieldCache(WeakReference<VoxelWorldView> world, long epoch, int radius,
                              int maxSteps, int maxExpanded, LocalDistanceField field) {}

    /**
     * Single-pass bounded Dijkstra using the legacy horizontal Chebyshev radius and geometric costs.
     */
    public static Map<SimPos, Double> reachableWithinRadius(VoxelWorldView world, SimPos start,
                                                            int radius, int maxExpanded) {
        if (start == null) {
            return Map.of();
        }
        SearchScratch search = acquireScratch();
        try {
            search.goals.clear();
            search(world, start, Integer.MAX_VALUE, maxExpanded, radius, true, search);
            Map<SimPos, Double> result = new LinkedHashMap<>();
            for (int i = 0; i < search.settledCount; i++) {
                int slot = search.settled[i];
                SimPos pos = unpack(search.keys[slot]);
                if (slot == 0 || world.canStand(pos)) {
                    result.put(pos, search.gScore[slot]);
                }
            }
            return result;
        } finally {
            search.inUse = false;
        }
    }

    private static int search(VoxelWorldView world, SimPos start, int stepCap, int maxExpanded,
                              int radius, boolean legacyRadius, SearchScratch search) {
        search.clear(legacyRadius);
        boolean goalSearch = search.goals.size != 0;
        boolean bounded = radius >= 0 || legacyRadius;
        double startY = world.standY(start);
        search.offer(start.asLong(), startY, 0.0,
                goalSearch ? search.heuristic(start.x(), start.z(), startY) : 0.0, -1, 0);
        int expanded = 0;
        int startX = start.x();
        int startYBlock = start.y();
        int startZ = start.z();

        while (search.heapSize > 0 && (goalSearch || search.settledCount < maxExpanded)) {
            int slot = search.pop();
            if (search.state[slot] != OPEN) {
                continue;
            }
            long key = search.keys[slot];
            search.settle(slot);
            if (goalSearch && search.goals.get(key) >= 0) {
                return slot;
            }
            int steps = search.stepCount[slot];
            if (steps >= stepCap) {
                continue;
            }
            if (expanded >= maxExpanded) {
                break;
            }
            expanded++;
            SimPos from = unpack(key);
            int fx = from.x();
            int fz = from.z();
            double fromY = search.standY[slot];
            double currentCost = search.gScore[slot];
            search.resetExpandedNodeCache();
            for (int dir = 0; dir < DX.length; dir++) {
                int stepX = DX[dir];
                int stepZ = DZ[dir];
                int nx = fx + stepX;
                int nz = fz + stepZ;
                if (bounded) {
                    int dx = Math.abs(nx - startX);
                    int dz = Math.abs(nz - startZ);
                    if ((legacyRadius ? Math.max(dx, dz) : dx + dz) > radius) {
                        continue;
                    }
                }
                SimPos next = resolveStep(world, from, fromY, nx, nz, stepX, stepZ, search);
                if (next == null) {
                    continue;
                }
                if (bounded) {
                    if (legacyRadius) {
                        if (Math.abs(next.y() - startYBlock) > 5) {
                            continue;
                        }
                    } else if (Math.abs(nx - startX) + Math.abs(next.y() - startYBlock) + Math.abs(nz - startZ) > radius) {
                        continue;
                    }
                }
                double nextY = search.resolvedStandY;
                double dy = nextY - fromY;
                double cost = (dy == 0.0) ? 1.0 : Math.sqrt(1.0 + dy * dy);
                if (!legacyRadius) {
                    if (dy < -1.1) {
                        cost += (-dy - 1.0) * 1.35;
                    } else if (dy > 0.6 && !world.getBlock(next.below()).hasStepTreadForStep(stepX, stepZ)) {
                        cost += 0.2;
                    }
                }
                search.offer(next.asLong(), nextY, currentCost + cost,
                        goalSearch ? search.heuristic(nx, nz, nextY) : 0.0, slot,
                        steps + 1, !legacyRadius);
            }
        }
        return -1;
    }

    private static boolean withinStepBudget(SimPos start, SimPos goal, int steps) {
        int dy = goal.y() - start.y();
        return Math.abs(start.x() - goal.x()) + Math.abs(start.z() - goal.z()) <= steps
                && dy <= steps && dy >= -steps * MAX_SAFE_DROP;
    }

    private static boolean isIsolatedTargetIsland(VoxelWorldView world, SimPos start, SearchScratch search) {
        if (search.goals.size >= ISLAND_BUDGET) {
            return false;
        }
        search.cells.clear();
        int tail = search.goals.size;
        for (int i = 0; i < tail; i++) {
            long key = search.goalKeys[i];
            search.islandQueue[i] = key;
            int cell = search.cells.slot(key);
            search.cells.values[cell] = i;
        }
        for (int head = 0; head < tail; head++) {
            SimPos current = unpack(search.islandQueue[head]);
            for (int dir = 0; dir < DX.length; dir++) {
                int px = current.x() + DX[dir];
                int pz = current.z() + DZ[dir];
                for (int dy = -1; dy <= MAX_SAFE_DROP; dy++) {
                    SimPos previous = new SimPos(px, current.y() + dy, pz);
                    long key = previous.asLong();
                    if (search.cells.get(key) >= 0 || (!previous.equals(start) && !world.canTraverse(previous))) {
                        continue;
                    }
                    search.resetExpandedNodeCache();
                    if (current.equals(resolveStep(world, previous, world.standY(previous),
                            current.x(), current.z(), current.x() - px, current.z() - pz, search))) {
                        if (previous.equals(start)) {
                            return false;
                        }
                        search.islandQueue[tail] = key;
                        int cell = search.cells.slot(key);
                        search.cells.values[cell] = tail++;
                        if (tail == ISLAND_BUDGET) {
                            return false;
                        }
                    }
                }
            }
        }
        return true;
    }

    private static List<SimPos> pathToSlot(long[] keys, int[] parents, int steps, int slot) {
        SimPos[] path = new SimPos[steps + 1];
        for (int i = steps; i >= 0; i--) {
            path[i] = unpack(keys[slot]);
            slot = parents[slot];
        }
        return List.of(path);
    }

    private static double walkedDistance(VoxelWorldView world, List<SimPos> path) {
        double distance = 0.0;
        SimVec3 previous = world.standPoint(path.get(0));
        for (int i = 1; i < path.size(); i++) {
            SimVec3 point = world.standPoint(path.get(i));
            distance += previous.distanceTo(point);
            previous = point;
        }
        return distance;
    }

    private static SimPos unpack(long key) {
        return new SimPos((int) (key >> 38), (int) (key << 52 >> 52), (int) (key << 26 >> 38));
    }

    /** Position to dense label index, with O(1) epoch-stamped buckets for zero-fill reuse. */
    private static final class PositionIndex {
        private long[] keys;
        private int[] stamps;
        private int[] values;
        private int epoch = 1;
        private int size;

        PositionIndex(int expectedEntries) {
            int cap = tableCapacityFor(expectedEntries);
            this.keys = new long[cap];
            this.stamps = new int[cap];
            this.values = new int[cap];
        }

        static int tableCapacityFor(int expectedEntries) {
            int minCap = Math.max(16, (expectedEntries * 3) / 2 + 2);
            int cap = Integer.highestOneBit(minCap - 1) << 1;
            return cap > 0 ? cap : (1 << 30);
        }

        void clear() {
            size = 0;
            if (++epoch == 0) {
                Arrays.fill(stamps, 0);
                epoch = 1;
            }
        }

        int get(long key) {
            int slot = bucket(key);
            return stamps[slot] == epoch ? values[slot] : -1;
        }

        int slot(long key) {
            int slot = bucket(key);
            if (stamps[slot] == epoch) {
                return slot;
            }
            if (size >= (keys.length * 2) / 3) {
                grow();
                slot = bucket(key);
            }
            keys[slot] = key;
            stamps[slot] = epoch;
            values[slot] = -1;
            size++;
            return slot;
        }

        private int bucket(long key) {
            long hash = (key ^ (key >>> 33)) * 0xff51afd7ed558ccdL;
            int mask = keys.length - 1;
            int slot = (int) (hash ^ (hash >>> 32)) & mask;
            while (stamps[slot] == epoch && keys[slot] != key) {
                slot = (slot + 1) & mask;
            }
            return slot;
        }

        private void grow() {
            long[] oldKeys = keys;
            int[] oldStamps = stamps;
            int[] oldValues = values;
            int capacity = keys.length * 2;
            keys = new long[capacity];
            stamps = new int[capacity];
            values = new int[capacity];
            for (int i = 0; i < oldKeys.length; i++) {
                if (oldStamps[i] == epoch) {
                    int slot = bucket(oldKeys[i]);
                    keys[slot] = oldKeys[i];
                    stamps[slot] = epoch;
                    values[slot] = oldValues[i];
                }
            }
        }
    }

    private static final class SearchScratch {
        private static final int INITIAL_NODES = 2048;

        boolean inUse;
        final PositionIndex cells = new PositionIndex(16_384);
        final PositionIndex goals = new PositionIndex(64);
        final long[] islandQueue = new long[ISLAND_BUDGET];
        long[] goalKeys = new long[32];
        double[] goalY = new double[32];
        int[] goalX = new int[32];
        int[] goalZ = new int[32];

        long[] keys = new long[INITIAL_NODES];
        double[] gScore = new double[INITIAL_NODES];
        double[] standY = new double[INITIAL_NODES];
        int[] parentSlot = new int[INITIAL_NODES];
        int[] stepCount = new int[INITIAL_NODES];
        int[] nextLabel = new int[INITIAL_NODES];
        byte[] state = new byte[INITIAL_NODES];
        int[] settled = new int[INITIAL_NODES];
        int count;
        int settledCount;

        int[] heapSlots = new int[INITIAL_NODES];
        double[] heapF = new double[INITIAL_NODES];
        int heapSize;
        boolean preserveLegacyTies;

        // Per-expanded-node micro-caches (zero heap alloc across 4 cardinal probes).
        byte jumpHeadClear = -1;
        SimBlockState fromBelowState;
        double resolvedStandY;

        void clear(boolean legacyRadius) {
            cells.clear();
            count = settledCount = heapSize = 0;
            preserveLegacyTies = legacyRadius;
        }

        void resetExpandedNodeCache() {
            jumpHeadClear = -1;
            fromBelowState = null;
        }

        boolean isJumpHeadClear(VoxelWorldView world, SimPos from) {
            if (jumpHeadClear < 0) {
                jumpHeadClear = world.isPassable(from.above(2)) ? (byte) 1 : (byte) 0;
            }
            return jumpHeadClear != 0;
        }

        SimBlockState fromBelow(VoxelWorldView world, SimPos from) {
            if (fromBelowState == null) {
                fromBelowState = world.getBlock(from.below());
            }
            return fromBelowState;
        }

        void addGoal(SimPos goal, double height) {
            long key = goal.asLong();
            int cell = goals.slot(key);
            if (goals.values[cell] >= 0) {
                return;
            }
            int index = goals.size - 1;
            if (index == goalKeys.length) {
                int capacity = index * 2;
                goalKeys = Arrays.copyOf(goalKeys, capacity);
                goalY = Arrays.copyOf(goalY, capacity);
                goalX = Arrays.copyOf(goalX, capacity);
                goalZ = Arrays.copyOf(goalZ, capacity);
            }
            goals.values[cell] = index;
            goalKeys[index] = key;
            goalX[index] = goal.x();
            goalY[index] = height;
            goalZ[index] = goal.z();
        }

        double heuristic(int fx, int fz, double standYVal) {
            int gCount = goals.size;
            if (gCount == 0) {
                return 0.0;
            }
            if (gCount == 1) {
                double h = Math.abs(fx - goalX[0]) + Math.abs(fz - goalZ[0]);
                double v = standYVal - goalY[0];
                return v == 0.0 ? h : Math.sqrt(h * h + v * v);
            }
            // Each step moves one horizontal block. The norm of Manhattan horizontal
            // distance and physical rise lower-bounds the sum of geometric step costs.
            double best = Double.POSITIVE_INFINITY;
            for (int i = 0; i < gCount; i++) {
                double h = Math.abs(fx - goalX[i]) + Math.abs(fz - goalZ[i]);
                double v = standYVal - goalY[i];
                double d2 = h * h + v * v;
                if (d2 < best) {
                    best = d2;
                }
            }
            return Math.sqrt(best);
        }

        void offer(long key, double standYVal, double cost, double heuristic, int parent, int steps) {
            offer(key, standYVal, cost, heuristic, parent, steps, true);
        }

        void offer(long key, double standYVal, double cost, double heuristic, int parent, int steps, boolean keepShorter) {
            int cell = cells.slot(key);
            int head = cells.values[cell];
            for (int i = head; i >= 0; i = nextLabel[i]) {
                if (gScore[i] <= cost + EPSILON && (!keepShorter || stepCount[i] <= steps)) {
                    return;
                }
            }
            // With a step limit, a cheaper path can consume more steps. Keep both
            // nondominated labels and leave old parent chains intact for reconstruction.
            int previous = -1;
            for (int i = head; i >= 0; i = nextLabel[i]) {
                if (cost <= gScore[i] + EPSILON && (!keepShorter || steps <= stepCount[i])) {
                    if (state[i] == OPEN) {
                        state[i] = 0;
                    }
                    if (previous < 0) {
                        head = nextLabel[i];
                    } else {
                        nextLabel[previous] = nextLabel[i];
                    }
                } else {
                    previous = i;
                }
            }
            if (count == keys.length) {
                int capacity = count * 2;
                keys = Arrays.copyOf(keys, capacity);
                gScore = Arrays.copyOf(gScore, capacity);
                standY = Arrays.copyOf(standY, capacity);
                parentSlot = Arrays.copyOf(parentSlot, capacity);
                stepCount = Arrays.copyOf(stepCount, capacity);
                nextLabel = Arrays.copyOf(nextLabel, capacity);
                state = Arrays.copyOf(state, capacity);
                settled = Arrays.copyOf(settled, capacity);
            }
            int slot = count++;
            keys[slot] = key;
            gScore[slot] = cost;
            standY[slot] = standYVal;
            parentSlot[slot] = parent;
            stepCount[slot] = steps;
            nextLabel[slot] = head;
            state[slot] = OPEN;
            cells.values[cell] = slot;
            push(slot, cost + heuristic);
        }

        void settle(int slot) {
            state[slot] = SETTLED;
            settled[settledCount++] = slot;
        }

        private boolean comesBefore(int a, double fA, int b, double fB) {
            // Break exact f ties toward the goal, keeping the primary bound admissible.
            if (fA != fB) {
                return fA < fB;
            }
            if (preserveLegacyTies) {
                return false;
            }
            if (gScore[a] != gScore[b]) {
                return gScore[a] > gScore[b];
            }
            if (fA == gScore[a] && goals.size > 1) {
                int rankA = goals.get(keys[a]);
                int rankB = goals.get(keys[b]);
                if (rankA != rankB) {
                    return rankA >= 0 && (rankB < 0 || rankA < rankB);
                }
            }
            return a < b;
        }

        private void push(int slot, double f) {
            if (heapSize == heapSlots.length) {
                heapSlots = Arrays.copyOf(heapSlots, heapSize * 2);
                heapF = Arrays.copyOf(heapF, heapSize * 2);
            }
            int i = heapSize++;
            while (i > 0) {
                int parent = (i - 1) >>> 1;
                if (!comesBefore(slot, f, heapSlots[parent], heapF[parent])) {
                    break;
                }
                heapSlots[i] = heapSlots[parent];
                heapF[i] = heapF[parent];
                i = parent;
            }
            heapSlots[i] = slot;
            heapF[i] = f;
        }

        int pop() {
            int result = heapSlots[0];
            int last = --heapSize;
            int slot = heapSlots[last];
            double f = heapF[last];
            int i = 0;
            while (i * 2 + 1 < last) {
                int child = i * 2 + 1;
                int right = child + 1;
                if (right < last && comesBefore(heapSlots[right], heapF[right], heapSlots[child], heapF[child])) {
                    child = right;
                }
                if (!comesBefore(heapSlots[child], heapF[child], slot, f)) {
                    break;
                }
                heapSlots[i] = heapSlots[child];
                heapF[i] = heapF[child];
                i = child;
            }
            heapSlots[i] = slot;
            heapF[i] = f;
            return result;
        }
    }

    /** Speed recommendation for the segment arriving at this position. */
    public record CorridorWaypoint(SimPos pos, boolean sprintSafe, double recommendedSpeed) {}

    public static List<CorridorWaypoint> buildSprintCorridor(VoxelWorldView world, List<SimPos> rawPath) {
        return buildSprintCorridor(world, rawPath, p -> false, p -> world.getBlock(p).id().endsWith("_door"));
    }

    public static List<CorridorWaypoint> buildSprintCorridor(VoxelWorldView world, List<SimPos> rawPath,
                                                              Predicate<SimPos> isScaffoldBelow,
                                                              Predicate<SimPos> isDoorCell) {
        if (rawPath == null || rawPath.isEmpty()) {
            return List.of();
        }
        CorridorWaypoint first = new CorridorWaypoint(rawPath.get(0), false, 1.0);
        if (rawPath.size() == 1) {
            return List.of(first);
        }

        CorridorFloor floor = new CorridorFloor(world, isScaffoldBelow, isDoorCell);
        List<SimPos> pulled = new ArrayList<>();
        boolean[] sprintable = new boolean[rawPath.size()];
        pulled.add(first.pos());
        int last = rawPath.size() - 1;
        for (int i = 0; i < last; ) {
            SimPos anchor = rawPath.get(i);
            double baseY = world.standY(anchor);
            int next = i + 1;
            boolean sprintSegment = false;
            if (floor.isFlat(anchor, baseY) && !floor.isUnguardedLedge(anchor, baseY)) {
                int limit = i;
                for (int j = i + 1; j <= Math.min(last, i + CORRIDOR_LOOKAHEAD); j++) {
                    SimPos cell = rawPath.get(j);
                    if (cell.y() != anchor.y() || !floor.isFlat(cell, baseY)
                            || floor.isUnguardedLedge(cell, baseY)) {
                        break;
                    }
                    limit = j;
                }
                for (int j = limit; j > i; j--) {
                    SimPos candidate = rawPath.get(j);
                    sprintSegment = floor.isClear(anchor, candidate, baseY, true);
                    if (sprintSegment || (j > i + 1 && floor.isClear(anchor, candidate, baseY, false))) {
                        next = j;
                        break;
                    }
                }
            }
            i = next;
            sprintable[pulled.size()] = sprintSegment;
            pulled.add(rawPath.get(i));
        }

        SimPos goal = rawPath.get(last);
        List<CorridorWaypoint> result = new ArrayList<>();
        result.add(first);
        for (int i = 1; i < pulled.size(); i++) {
            SimPos start = pulled.get(i - 1);
            SimPos end = pulled.get(i);
            double length = Math.sqrt(start.distSqr(end));
            boolean runEnds = i + 1 == pulled.size() || !sprintable[i + 1]
                    || !smoothHeading(start, end, pulled.get(i + 1));
            boolean sprint = sprintable[i] && (runEnds ? length >= 3.2 : length > 1.75);
            if (sprint) {
                if (runEnds) {
                    SimPos braking = floor.brakingPoint(start, end, goal, length);
                    if (braking != null) {
                        result.add(new CorridorWaypoint(braking, true, 1.46));
                    }
                    sprint = false;
                } else {
                    sprint = end.distSqr(goal) > 4.0;
                }
            }
            result.add(new CorridorWaypoint(end, sprint, sprint ? 1.46 : 1.0));
        }
        return List.copyOf(result);
    }

    private static boolean smoothHeading(SimPos a, SimPos b, SimPos c) {
        long x1 = b.x() - a.x(), z1 = b.z() - a.z();
        long x2 = c.x() - b.x(), z2 = c.z() - b.z();
        long dot = x1 * x2 + z1 * z2;
        if (dot <= 0) {
            return false;
        }
        long len1Sq = x1 * x1 + z1 * z1;
        long len2Sq = x2 * x2 + z2 * z2;
        return (double) dot * (double) dot >= COS_MAX_SPRINT_TURN_SQ * (double) len1Sq * (double) len2Sq;
    }

    private record CorridorFloor(VoxelWorldView world, Predicate<SimPos> scaffold, Predicate<SimPos> door) {
        boolean isFlat(SimPos cell, double baseY) {
            return world.canStand(cell) && Math.abs(world.standY(cell) - baseY) <= FLOOR_TOLERANCE
                    && !scaffold.test(cell) && !door.test(cell) && !door.test(cell.above())
                    && world.getBlock(cell).isPassable() && world.getBlock(cell.above()).isPassable()
                    && !world.getBlock(cell.below()).isStair();
        }

        boolean isUnguardedLedge(SimPos cell, double baseY) {
            for (int dir = 0; dir < DX.length; dir++) {
                SimPos edge = cell.offset(DX[dir], 0, DZ[dir]);
                if (isGuard(edge) || isGuard(edge.above())) {
                    continue;
                }
                SimPos below = edge.below();
                if (hasFloor(below) && world.standY(edge) >= baseY - 1.5) {
                    continue;
                }
                if (hasFloor(below.below()) && world.standY(below) >= baseY - 1.5) {
                    continue;
                }
                return true;
            }
            return false;
        }

        private boolean hasFloor(SimPos block) {
            return world.inBounds(block) && world.hasWalkableFloor(world.getBlock(block));
        }

        private boolean isGuard(SimPos cell) {
            if (!world.inBounds(cell)) {
                return false;
            }
            SimBlockState state = world.getBlock(cell);
            return !state.isLiquid() && !state.isPassable() && state.collisionMaxY() >= 0.875;
        }

        boolean isClear(SimPos start, SimPos end, double baseY, boolean forSprint) {
            if (start.y() != end.y()) {
                return false;
            }
            double x = start.x() + 0.5;
            double z = start.z() + 0.5;
            int dx = end.x() - start.x();
            int dz = end.z() - start.z();
            int minX = Math.min(start.x(), end.x());
            int maxX = Math.max(start.x(), end.x());
            int minZ = Math.min(start.z(), end.z());
            int maxZ = Math.max(start.z(), end.z());
            // Intersect the centerline with cells enlarged by the player half-width in O(|dx| + |dz|).
            // The swept supercover catches brief corner contacts between discrete samples.
            for (int cx = minX; cx <= maxX; cx++) {
                double xEnter = axisEnter(x, dx, cx);
                double xExit = axisExit(x, dx, cx);
                double t0 = Math.max(0.0, xEnter);
                double t1 = Math.min(1.0, xExit);
                if (t0 > t1 + EPSILON) {
                    continue;
                }
                double za = z + t0 * dz;
                double zb = z + t1 * dz;
                int czLo = Math.max(minZ, (int) Math.floor(Math.min(za, zb) - CORRIDOR_HALF_WIDTH - EPSILON));
                int czHi = Math.min(maxZ, (int) Math.floor(Math.max(za, zb) + CORRIDOR_HALF_WIDTH + EPSILON));
                for (int cz = czLo; cz <= czHi; cz++) {
                    double enters = Math.max(t0, axisEnter(z, dz, cz));
                    double exits = Math.min(t1, axisExit(z, dz, cz));
                    if (enters <= exits + EPSILON) {
                        SimPos cell = new SimPos(cx, start.y(), cz);
                        if (!isFlat(cell, baseY) || (forSprint && isUnguardedLedge(cell, baseY))) {
                            return false;
                        }
                    }
                }
            }
            return true;
        }

        private static double axisEnter(double origin, int delta, int cell) {
            if (delta == 0) {
                return Double.NEGATIVE_INFINITY;
            }
            double edge = delta > 0 ? cell - CORRIDOR_HALF_WIDTH : cell + 1 + CORRIDOR_HALF_WIDTH;
            return (edge - origin) / delta;
        }

        private static double axisExit(double origin, int delta, int cell) {
            if (delta == 0) {
                return Double.POSITIVE_INFINITY;
            }
            double edge = delta > 0 ? cell + 1 + CORRIDOR_HALF_WIDTH : cell - CORRIDOR_HALF_WIDTH;
            return (edge - origin) / delta;
        }

        SimPos brakingPoint(SimPos start, SimPos end, SimPos goal, double length) {
            double idealX = end.x() + (start.x() - end.x()) * 2.0 / length;
            double idealZ = end.z() + (start.z() - end.z()) * 2.0 / length;
            int centerX = (int) Math.round(idealX);
            int centerZ = (int) Math.round(idealZ);
            double baseY = world.standY(start);
            SimPos best = null;
            double bestError = Double.POSITIVE_INFINITY;
            for (int z = centerZ - 1; z <= centerZ + 1; z++) {
                for (int x = centerX - 1; x <= centerX + 1; x++) {
                    SimPos point = new SimPos(x, end.y(), z);
                    double arrival = point.distSqr(end);
                    double cruise = point.distSqr(start);
                    if (arrival < 3.24 || arrival > 5.0 || cruise == 0.0 || cruise >= length * length
                            || (!end.equals(goal) && point.distSqr(goal) <= 4.0)) {
                        continue;
                    }
                    double error = (x - idealX) * (x - idealX) + (z - idealZ) * (z - idealZ);
                    if (error < bestError && isClear(start, point, baseY, true) && isClear(point, end, baseY, true)) {
                        best = point;
                        bestError = error;
                    }
                }
            }
            return best;
        }
    }

    private static SimPos resolveStep(VoxelWorldView world, SimPos from, double fromStandY,
                                      int nx, int nz, int dx, int dz, SearchScratch search) {
        int fy = from.y();
        PositionIndex goals = search.goals;

        // 1. Same voxel Y (flat walk, stepping onto/off bottom slab, or walking through a wooden door).
        SimPos flat = new SimPos(nx, fy, nz);
        if (usableNode(world, flat, goals)) {
            double toStandY = world.standY(flat);
            double rise = toStandY - fromStandY;
            if (rise <= 1.001 && rise >= -1.001) {
                if (rise <= 0.501 || search.isJumpHeadClear(world, from)) {
                    search.resolvedStandY = toStandY;
                    return flat;
                }
            }
        }

        // 2. Step or 1-block jump UP (fy + 1): aligned stair treads auto-step smoothly; non-aligned/full blocks require from.above(2).
        SimPos up = new SimPos(nx, fy + 1, nz);
        if (usableNode(world, up, goals)
                && (world.getBlock(flat).hasStepTreadForStep(dx, dz) || search.isJumpHeadClear(world, from))) {
            double toStandY = world.standY(up);
            double rise = toStandY - fromStandY;
            if (rise <= 1.001 && rise >= -0.5) {
                search.resolvedStandY = toStandY;
                return up;
            }
        }

        // 3. Step or safe drop DOWN (fy - 1 down to fy - MAX_SAFE_DROP).
        if (!world.isTraversableFoot(flat)) {
            return null;
        }
        boolean headOpen = world.isTraversableFoot(up);
        if (!headOpen && !search.fromBelow(world, from).hasStepTreadForStep(-dx, -dz)) {
            return null;
        }
        int maxDrop = headOpen ? MAX_SAFE_DROP : 1;
        for (int drop = 1; drop <= maxDrop; drop++) {
            SimPos candidate = new SimPos(nx, fy - drop, nz);
            if (!world.inBounds(candidate)) {
                return null;
            }
            if (usableNode(world, candidate, goals)) {
                double toStandY = world.standY(candidate);
                double fall = fromStandY - toStandY;
                if (fall <= MAX_SAFE_DROP + 0.5) {
                    search.resolvedStandY = toStandY;
                    return candidate;
                }
                return null;
            }
            if (!world.isTraversableFoot(candidate)) {
                return null;
            }
        }
        return null;
    }

    private static boolean usableNode(VoxelWorldView world, SimPos pos, PositionIndex goals) {
        return goals.size != 0 && goals.get(pos.asLong()) >= 0 ? world.canStand(pos) : world.canTraverse(pos);
    }

}
