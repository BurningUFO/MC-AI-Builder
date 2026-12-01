package dev.mcaibuilder.bridge.sim;

import java.util.ArrayList;
import java.util.Collections;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.PriorityQueue;
import java.util.Set;

/**
 * Pure 3D Voxel A* Pathfinder over {@link VoxelWorldView} supporting up to {@link #MAX_STEPS} (512) steps,
 * stairs, bottom slabs (0.5 step), hand-openable doors, 1-block jumps, and safe 1–3 block descents.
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

    private record Node(SimPos pos, long key, int steps, double g, double f) implements Comparable<Node> {
        @Override
        public int compareTo(Node other) {
            return Double.compare(this.f, other.f);
        }
    }

    private static final class SearchBuffers {
        final PriorityQueue<Node> open = new PriorityQueue<>(256);
        final Map<Long, Double> bestG = new HashMap<>(1024);
        final Map<Long, SimPos> parent = new HashMap<>(1024);
        final Map<Long, SimPos> posByKey = new HashMap<>(1024);
        final Set<Long> closed = new HashSet<>(1024);

        void clear() {
            open.clear();
            bestG.clear();
            parent.clear();
            posByKey.clear();
            closed.clear();
        }
    }

    private static final ThreadLocal<SearchBuffers> BUFFERS = ThreadLocal.withInitial(SearchBuffers::new);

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
        if (!world.canStand(goal)) {
            return PathResult.UNREACHABLE;
        }
        int stepCap = Math.max(1, Math.min(maxSteps, MAX_STEPS));
        if (start.distManhattan(goal) > stepCap * 2) {
            return PathResult.UNREACHABLE;
        }

        PriorityQueue<Node> open = new PriorityQueue<>();
        Map<Long, Double> bestG = new HashMap<>(512);
        Map<Long, SimPos> parent = new HashMap<>(512);
        Map<Long, SimPos> posByKey = new HashMap<>(512);
        Set<Long> closed = new HashSet<>(512);

        long startKey = start.asLong();
        bestG.put(startKey, 0.0);
        posByKey.put(startKey, start);
        open.add(new Node(start, startKey, 0, 0.0, heuristic(start, goal)));

        int expanded = 0;
        long goalKey = goal.asLong();

        while (!open.isEmpty() && expanded < MAX_EXPANDED_NODES) {
            Node cur = open.poll();
            if (!closed.add(cur.key)) {
                continue;
            }
            if (cur.key == goalKey) {
                return reconstruct(world, parent, posByKey, startKey, goalKey);
            }
            if (cur.steps >= stepCap) {
                continue;
            }
            expanded++;

            SimPos p = cur.pos;
            double curStandY = world.standY(p);

            for (int dir = 0; dir < 4; dir++) {
                int nx = p.x() + DX[dir];
                int nz = p.z() + DZ[dir];

                SimPos neighbor = resolveStep(world, p, curStandY, nx, nz, goal);
                if (neighbor == null) {
                    continue;
                }
                long nKey = neighbor.asLong();
                if (closed.contains(nKey)) {
                    continue;
                }
                double dy = world.standY(neighbor) - curStandY;
                double stepCost = Math.sqrt(1.0 + dy * dy);
                if (dy < -1.1) {
                    stepCost += (-dy - 1.0) * 1.35;
                } else if (dy > 0.6 && !world.getBlock(neighbor.below()).hasStepTread()) {
                    stepCost += 0.2;
                }
                double tentativeG = cur.g + stepCost;
                Double prevG = bestG.get(nKey);
                if (prevG == null || tentativeG + 1e-6 < prevG) {
                    bestG.put(nKey, tentativeG);
                    parent.put(nKey, p);
                    posByKey.put(nKey, neighbor);
                    open.add(new Node(neighbor, nKey, cur.steps + 1, tentativeG, tentativeG + heuristic(neighbor, goal)));
                }
            }
        }
        return PathResult.UNREACHABLE;
    }

    public static MultiGoalResult findPathToAny(VoxelWorldView world,
                                                SimPos start,
                                                List<SimPos> goals,
                                                SimPos targetCenter,
                                                int maxSteps) {
        if (start == null || goals == null || goals.isEmpty()) {
            return MultiGoalResult.UNREACHABLE;
        }
        int stepCap = Math.max(1, Math.min(maxSteps, MAX_STEPS));
        Map<Long, SimPos> goalMap = new HashMap<>(goals.size() * 2);
        List<SimPos> validGoals = new ArrayList<>(goals.size());
        for (SimPos g : goals) {
            if (g != null && start.distManhattan(g) <= stepCap * 2 && world.canStand(g)) {
                if (start.equals(g)) {
                    return new MultiGoalResult(true, g, List.of(start), 0.0);
                }
                if (goalMap.putIfAbsent(g.asLong(), g) == null) {
                    validGoals.add(g);
                }
            }
        }
        if (validGoals.isEmpty()) {
            return MultiGoalResult.UNREACHABLE;
        }
        if (isIsolatedTargetIsland(world, start, validGoals, goalMap, 64)) {
            return MultiGoalResult.UNREACHABLE;
        }

        SearchBuffers buf = BUFFERS.get();
        buf.clear();
        PriorityQueue<Node> open = buf.open;
        Map<Long, Double> bestG = buf.bestG;
        Map<Long, SimPos> parent = buf.parent;
        Map<Long, SimPos> posByKey = buf.posByKey;
        Set<Long> closed = buf.closed;

        long startKey = start.asLong();
        bestG.put(startKey, 0.0);
        posByKey.put(startKey, start);
        open.add(new Node(start, startKey, 0, 0.0, multiHeuristic(start, validGoals, targetCenter)));

        int expanded = 0;
        while (!open.isEmpty() && expanded < MAX_EXPANDED_NODES) {
            Node cur = open.poll();
            if (!closed.add(cur.key)) {
                continue;
            }
            SimPos matchedGoal = goalMap.get(cur.key);
            if (matchedGoal != null) {
                PathResult pr = reconstruct(world, parent, posByKey, startKey, cur.key);
                return pr.reachable()
                        ? new MultiGoalResult(true, matchedGoal, pr.waypoints(), pr.distance())
                        : MultiGoalResult.UNREACHABLE;
            }
            if (cur.steps >= stepCap) {
                continue;
            }
            expanded++;

            SimPos p = cur.pos;
            double curStandY = world.standY(p);

            for (int dir = 0; dir < 4; dir++) {
                int nx = p.x() + DX[dir];
                int nz = p.z() + DZ[dir];

                SimPos neighbor = resolveStepMulti(world, p, curStandY, nx, nz, goalMap);
                if (neighbor == null) {
                    continue;
                }
                long nKey = neighbor.asLong();
                if (closed.contains(nKey)) {
                    continue;
                }
                double dy = world.standY(neighbor) - curStandY;
                double stepCost = Math.sqrt(1.0 + dy * dy);
                if (dy < -1.1) {
                    stepCost += (-dy - 1.0) * 1.35;
                } else if (dy > 0.6 && !world.getBlock(neighbor.below()).hasStepTread()) {
                    stepCost += 0.2;
                }
                double tentativeG = cur.g + stepCost;
                Double prevG = bestG.get(nKey);
                if (prevG == null || tentativeG + 1e-6 < prevG) {
                    bestG.put(nKey, tentativeG);
                    parent.put(nKey, p);
                    posByKey.put(nKey, neighbor);
                    double h = multiHeuristic(neighbor, validGoals, targetCenter);
                    open.add(new Node(neighbor, nKey, cur.steps + 1, tentativeG, tentativeG + h));
                }
            }
        }
        return MultiGoalResult.UNREACHABLE;
    }

    private static SimPos resolveStepMulti(VoxelWorldView world, SimPos from, double fromStandY,
                                           int nx, int nz, Map<Long, SimPos> goals) {
        int fy = from.y();
        SimPos flat = new SimPos(nx, fy, nz);
        if (usableMultiNode(world, flat, goals)) {
            double toStandY = world.standY(flat);
            double rise = toStandY - fromStandY;
            if (rise <= 1.001 && rise >= -1.001) {
                if (rise <= 0.501 || world.isPassable(from.above(2))) {
                    return flat;
                }
            }
        }
        SimPos up = new SimPos(nx, fy + 1, nz);
        if (usableMultiNode(world, up, goals)
                && (world.getBlock(up.below()).hasStepTread() || world.isPassable(from.above(2)))) {
            double rise = world.standY(up) - fromStandY;
            if (rise <= 1.001 && rise >= -0.5) {
                return up;
            }
        }
        SimPos stepOutFeet = new SimPos(nx, fy, nz);
        if (!world.isTraversableFoot(stepOutFeet)) {
            return null;
        }
        SimPos stepOutHead = new SimPos(nx, fy + 1, nz);
        boolean headOpen = world.isTraversableFoot(stepOutHead);
        boolean fromStair = world.getBlock(from.below()).hasStepTread();
        if (!headOpen && !fromStair) {
            return null;
        }
        int maxDrop = headOpen ? MAX_SAFE_DROP : 1;
        for (int drop = 1; drop <= maxDrop; drop++) {
            SimPos candidate = new SimPos(nx, fy - drop, nz);
            if (!world.inBounds(candidate)) {
                return null;
            }
            if (usableMultiNode(world, candidate, goals)) {
                double fall = fromStandY - world.standY(candidate);
                return fall <= MAX_SAFE_DROP + 0.5 ? candidate : null;
            }
            if (!world.isTraversableFoot(candidate)) {
                return null;
            }
        }
        return null;
    }

    private static boolean usableMultiNode(VoxelWorldView world, SimPos pos, Map<Long, SimPos> goals) {
        return goals.containsKey(pos.asLong()) ? world.canStand(pos) : world.canTraverse(pos);
    }

    /**
     * Exact reverse-predecessor BFS up to {@code budget} nodes from {@code validGoals}.
     * If the backward-reachable component is smaller than {@code budget} and does not contain {@code start},
     * then {@code validGoals} is a disconnected upper ledge/island and forward A* can skip expanding the world.
     */
    private static boolean isIsolatedTargetIsland(VoxelWorldView world,
                                                  SimPos start,
                                                  List<SimPos> validGoals,
                                                  Map<Long, SimPos> goalMap,
                                                  int budget) {
        if (validGoals.size() >= budget) {
            return false;
        }
        SimPos[] queue = new SimPos[budget + 8];
        Set<Long> visited = new HashSet<>(budget * 2);
        int head = 0;
        int tail = 0;
        long startKey = start.asLong();

        for (SimPos g : validGoals) {
            long gk = g.asLong();
            if (gk == startKey) {
                return false;
            }
            if (visited.add(gk)) {
                queue[tail++] = g;
                if (tail >= budget) {
                    return false;
                }
            }
        }

        while (head < tail) {
            SimPos cur = queue[head++];
            int cx = cur.x();
            int cy = cur.y();
            int cz = cur.z();
            for (int dir = 0; dir < 4; dir++) {
                int px = cx + DX[dir];
                int pz = cz + DZ[dir];
                for (int dy = -1; dy <= MAX_SAFE_DROP; dy++) {
                    SimPos prev = new SimPos(px, cy + dy, pz);
                    long pk = prev.asLong();
                    if (visited.contains(pk)) {
                        continue;
                    }
                    if (pk != startKey && !world.canTraverse(prev)) {
                        continue;
                    }
                    SimPos forward = resolveStepMulti(world, prev, world.standY(prev), cx, cz, goalMap);
                    if (cur.equals(forward)) {
                        if (pk == startKey) {
                            return false;
                        }
                        visited.add(pk);
                        queue[tail++] = prev;
                        if (tail >= budget) {
                            return false;
                        }
                    }
                }
            }
        }
        return true;
    }

    private static double multiHeuristic(SimPos pos, List<SimPos> validGoals, SimPos targetCenter) {
        double best = Double.MAX_VALUE;
        for (int i = 0, n = validGoals.size(); i < n; i++) {
            double d = pos.distSqr(validGoals.get(i));
            if (d < best) {
                best = d;
            }
        }
        return best < Double.MAX_VALUE ? Math.sqrt(best) : 0.0;
    }

    /**
     * Single-pass bounded Dijkstra from {@code start} returning all reachable standing positions
     * within horizontal Chebyshev {@code radius} mapped to their path distance (takes ~0.02ms).
     */
    public static Map<SimPos, Double> reachableWithinRadius(VoxelWorldView world,
                                                            SimPos start,
                                                            int radius,
                                                            int maxExpanded) {
        if (start == null) {
            return Map.of();
        }
        Map<SimPos, Double> result = new LinkedHashMap<>();
        PriorityQueue<Node> open = new PriorityQueue<>();
        Map<Long, Double> bestG = new HashMap<>(256);
        Set<Long> closed = new HashSet<>(256);

        long startKey = start.asLong();
        bestG.put(startKey, 0.0);
        open.add(new Node(start, startKey, 0, 0.0, 0.0));

        int expanded = 0;
        while (!open.isEmpty() && expanded < maxExpanded) {
            Node cur = open.poll();
            if (!closed.add(cur.key)) {
                continue;
            }
            if (cur.key == startKey || world.canStand(cur.pos)) {
                result.put(cur.pos, cur.g);
            }
            expanded++;

            SimPos p = cur.pos;
            double curStandY = world.standY(p);
            for (int dir = 0; dir < 4; dir++) {
                int nx = p.x() + DX[dir];
                int nz = p.z() + DZ[dir];
                if (Math.abs(nx - start.x()) > radius || Math.abs(nz - start.z()) > radius) {
                    continue;
                }
                SimPos neighbor = resolveStepAnyStandable(world, p, curStandY, nx, nz);
                if (neighbor == null || Math.abs(neighbor.y() - start.y()) > 5) {
                    continue;
                }
                long nKey = neighbor.asLong();
                if (closed.contains(nKey)) {
                    continue;
                }
                double dy = world.standY(neighbor) - curStandY;
                double stepCost = Math.sqrt(1.0 + dy * dy);
                double tentativeG = cur.g + stepCost;
                Double prevG = bestG.get(nKey);
                if (prevG == null || tentativeG + 1e-6 < prevG) {
                    bestG.put(nKey, tentativeG);
                    open.add(new Node(neighbor, nKey, cur.steps + 1, tentativeG, tentativeG));
                }
            }
        }
        return result;
    }

    private static SimPos resolveStepAnyStandable(VoxelWorldView world, SimPos from, double fromStandY,
                                                  int nx, int nz) {
        int fy = from.y();
        SimPos flat = new SimPos(nx, fy, nz);
        if (world.canTraverse(flat)) {
            double rise = world.standY(flat) - fromStandY;
            if (rise <= 1.001 && rise >= -1.001 && (rise <= 0.501 || world.isPassable(from.above(2)))) {
                return flat;
            }
        }
        SimPos up = new SimPos(nx, fy + 1, nz);
        if (world.canTraverse(up)
                && (world.getBlock(up.below()).hasStepTread() || world.isPassable(from.above(2)))) {
            double rise = world.standY(up) - fromStandY;
            if (rise <= 1.001 && rise >= -0.5) {
                return up;
            }
        }
        if (!world.isTraversableFoot(new SimPos(nx, fy, nz))) {
            return null;
        }
        boolean headOpen = world.isTraversableFoot(new SimPos(nx, fy + 1, nz));
        boolean fromStair = world.getBlock(from.below()).hasStepTread();
        if (!headOpen && !fromStair) {
            return null;
        }
        int maxDrop = headOpen ? MAX_SAFE_DROP : 1;
        for (int drop = 1; drop <= maxDrop; drop++) {
            SimPos candidate = new SimPos(nx, fy - drop, nz);
            if (!world.inBounds(candidate)) {
                return null;
            }
            if (world.canTraverse(candidate)) {
                return (fromStandY - world.standY(candidate)) <= MAX_SAFE_DROP + 0.5 ? candidate : null;
            }
            if (!world.isTraversableFoot(candidate)) {
                return null;
            }
        }
        return null;
    }

    private static SimPos resolveStep(VoxelWorldView world, SimPos from, double fromStandY,
                                      int nx, int nz, SimPos goal) {
        int fy = from.y();

        // 1. Same voxel Y (flat walk, stepping onto/off bottom slab, or walking through a wooden door).
        SimPos flat = new SimPos(nx, fy, nz);
        if (usableNode(world, flat, goal)) {
            double toStandY = world.standY(flat);
            double rise = toStandY - fromStandY;
            if (rise <= 1.001 && rise >= -1.001) {
                if (rise <= 0.501 || world.isPassable(from.above(2))) {
                    return flat;
                }
            }
        }

        // 2. Step or 1-block jump UP (fy + 1): stair treads auto-step smoothly; full blocks require from.above(2).
        SimPos up = new SimPos(nx, fy + 1, nz);
        if (usableNode(world, up, goal)
                && (world.getBlock(up.below()).hasStepTread() || world.isPassable(from.above(2)))) {
            double rise = world.standY(up) - fromStandY;
            if (rise <= 1.001 && rise >= -0.5) {
                return up;
            }
        }

        // 3. Step or safe drop DOWN (fy - 1 down to fy - MAX_SAFE_DROP).
        SimPos stepOutFeet = new SimPos(nx, fy, nz);
        if (!world.isTraversableFoot(stepOutFeet)) {
            return null;
        }
        SimPos stepOutHead = new SimPos(nx, fy + 1, nz);
        boolean headOpen = world.isTraversableFoot(stepOutHead);
        boolean fromStair = world.getBlock(from.below()).hasStepTread();
        if (!headOpen && !fromStair) {
            return null;
        }
        int maxDrop = headOpen ? MAX_SAFE_DROP : 1;
        for (int drop = 1; drop <= maxDrop; drop++) {
            SimPos candidate = new SimPos(nx, fy - drop, nz);
            if (!world.inBounds(candidate)) {
                return null;
            }
            if (usableNode(world, candidate, goal)) {
                double fall = fromStandY - world.standY(candidate);
                return fall <= MAX_SAFE_DROP + 0.5 ? candidate : null;
            }
            if (!world.isTraversableFoot(candidate)) {
                return null;
            }
        }
        return null;
    }

    private static boolean usableNode(VoxelWorldView world, SimPos pos, SimPos goal) {
        return pos.equals(goal) ? world.canStand(pos) : world.canTraverse(pos);
    }

    private static double heuristic(SimPos a, SimPos b) {
        return Math.sqrt(a.distSqr(b));
    }

    private static PathResult reconstruct(VoxelWorldView world, Map<Long, SimPos> parent,
                                          Map<Long, SimPos> posByKey, long startKey, long goalKey) {
        List<SimPos> path = new ArrayList<>();
        long cur = goalKey;
        while (true) {
            SimPos p = posByKey.get(cur);
            path.add(p);
            if (cur == startKey) {
                break;
            }
            SimPos prev = parent.get(cur);
            if (prev == null) {
                return PathResult.UNREACHABLE;
            }
            cur = prev.asLong();
        }
        Collections.reverse(path);
        double dist = 0.0;
        for (int i = 1; i < path.size(); i++) {
            dist += world.standPoint(path.get(i - 1)).distanceTo(world.standPoint(path.get(i)));
        }
        return new PathResult(true, List.copyOf(path), dist);
    }

    /**
     * 3D Voxel A* allowing Minecraft 1.20.1 1-block crawl/swimming pose (0.6 height) to enter/exit
     * 1-block-high attic crawlspaces when placing interior furnishings.
     */
    public static MultiGoalResult findPathAllowingCrawl(VoxelWorldView world,
                                                        SimPos start,
                                                        List<SimPos> goals,
                                                        SimPos targetCenter,
                                                        int maxSteps) {
        if (start == null || goals == null || goals.isEmpty()) {
            return MultiGoalResult.UNREACHABLE;
        }
        int stepCap = Math.max(1, Math.min(maxSteps, MAX_STEPS));
        Map<Long, SimPos> goalMap = new HashMap<>(goals.size() * 2);
        List<SimPos> validGoals = new ArrayList<>(goals.size());
        for (SimPos g : goals) {
            if (g != null && start.distManhattan(g) <= stepCap * 2 && world.canOccupy(g)) {
                if (start.equals(g)) {
                    return new MultiGoalResult(true, g, List.of(start), 0.0);
                }
                if (goalMap.putIfAbsent(g.asLong(), g) == null) {
                    validGoals.add(g);
                }
            }
        }
        if (validGoals.isEmpty()) {
            return MultiGoalResult.UNREACHABLE;
        }

        PriorityQueue<Node> open = new PriorityQueue<>();
        Map<Long, Double> bestG = new HashMap<>(512);
        Map<Long, SimPos> parent = new HashMap<>(512);
        Map<Long, SimPos> posByKey = new HashMap<>(512);
        Set<Long> closed = new HashSet<>(512);

        long startKey = start.asLong();
        bestG.put(startKey, 0.0);
        posByKey.put(startKey, start);
        open.add(new Node(start, startKey, 0, 0.0, multiHeuristic(start, validGoals, targetCenter)));

        int expanded = 0;
        while (!open.isEmpty() && expanded < MAX_EXPANDED_NODES) {
            Node cur = open.poll();
            if (!closed.add(cur.key)) {
                continue;
            }
            SimPos matchedGoal = goalMap.get(cur.key);
            if (matchedGoal != null) {
                PathResult pr = reconstruct(world, parent, posByKey, startKey, cur.key);
                return pr.reachable()
                        ? new MultiGoalResult(true, matchedGoal, pr.waypoints(), pr.distance())
                        : MultiGoalResult.UNREACHABLE;
            }
            if (cur.steps >= stepCap) {
                continue;
            }
            expanded++;

            SimPos p = cur.pos;
            double curStandY = world.standY(p);

            for (int dir = 0; dir < 4; dir++) {
                int nx = p.x() + DX[dir];
                int nz = p.z() + DZ[dir];
                SimPos neighbor = resolveCrawlStep(world, p, curStandY, nx, nz, goalMap);
                if (neighbor == null) {
                    continue;
                }
                long nKey = neighbor.asLong();
                if (closed.contains(nKey)) {
                    continue;
                }
                double dy = world.standY(neighbor) - curStandY;
                double stepCost = Math.sqrt(1.0 + dy * dy) + (world.canStand(neighbor) ? 0.0 : 0.35);
                if (dy < -1.1) {
                    stepCost += (-dy - 1.0) * 1.35;
                }
                double tentativeG = cur.g + stepCost;
                Double prevG = bestG.get(nKey);
                if (prevG == null || tentativeG + 1e-6 < prevG) {
                    bestG.put(nKey, tentativeG);
                    parent.put(nKey, p);
                    posByKey.put(nKey, neighbor);
                    double h = multiHeuristic(neighbor, validGoals, targetCenter);
                    open.add(new Node(neighbor, nKey, cur.steps + 1, tentativeG, tentativeG + h));
                }
            }
        }
        return MultiGoalResult.UNREACHABLE;
    }

    public static PathResult findNearestStandableFromCrawl(VoxelWorldView world, SimPos start, int maxExpanded) {
        if (start == null) {
            return PathResult.UNREACHABLE;
        }
        if (world.canStand(start)) {
            return new PathResult(true, List.of(start), 0.0);
        }
        PriorityQueue<Node> open = new PriorityQueue<>();
        Map<Long, Double> bestG = new HashMap<>(128);
        Map<Long, SimPos> parent = new HashMap<>(128);
        Map<Long, SimPos> posByKey = new HashMap<>(128);
        Set<Long> closed = new HashSet<>(128);

        long startKey = start.asLong();
        bestG.put(startKey, 0.0);
        posByKey.put(startKey, start);
        open.add(new Node(start, startKey, 0, 0.0, 0.0));

        int expanded = 0;
        while (!open.isEmpty() && expanded < maxExpanded) {
            Node cur = open.poll();
            if (!closed.add(cur.key)) {
                continue;
            }
            if (cur.key != startKey && world.canStand(cur.pos)) {
                return reconstruct(world, parent, posByKey, startKey, cur.key);
            }
            expanded++;
            SimPos p = cur.pos;
            double curStandY = world.standY(p);
            for (int dir = 0; dir < 4; dir++) {
                SimPos neighbor = resolveCrawlStep(world, p, curStandY, p.x() + DX[dir], p.z() + DZ[dir], Map.of());
                if (neighbor == null) {
                    continue;
                }
                long nKey = neighbor.asLong();
                if (closed.contains(nKey)) {
                    continue;
                }
                double dy = world.standY(neighbor) - curStandY;
                double tentativeG = cur.g + Math.sqrt(1.0 + dy * dy);
                Double prevG = bestG.get(nKey);
                if (prevG == null || tentativeG + 1e-6 < prevG) {
                    bestG.put(nKey, tentativeG);
                    parent.put(nKey, p);
                    posByKey.put(nKey, neighbor);
                    open.add(new Node(neighbor, nKey, cur.steps + 1, tentativeG, tentativeG));
                }
            }
        }
        return PathResult.UNREACHABLE;
    }

    private static SimPos resolveCrawlStep(VoxelWorldView world, SimPos from, double fromStandY,
                                           int nx, int nz, Map<Long, SimPos> goals) {
        int fy = from.y();
        SimPos flat = new SimPos(nx, fy, nz);
        if (usableCrawlNode(world, flat, goals)) {
            double rise = world.standY(flat) - fromStandY;
            if (rise <= 1.001 && rise >= -1.001
                    && (rise <= 0.501 || world.isTraversableFoot(from.above()))) {
                return flat;
            }
        }
        SimPos up = new SimPos(nx, fy + 1, nz);
        if (usableCrawlNode(world, up, goals) && world.isTraversableFoot(from.above())
                && (world.getBlock(up.below()).hasStepTread()
                        || (world.canStand(from) && world.isPassable(from.above(2))))) {
            double rise = world.standY(up) - fromStandY;
            if (rise <= 1.001 && rise >= -0.5) {
                return up;
            }
        }
        SimPos stepOutFeet = new SimPos(nx, fy, nz);
        if (!world.isTraversableFoot(stepOutFeet)) {
            return null;
        }
        int maxDrop = world.isTraversableFoot(new SimPos(nx, fy + 1, nz)) ? MAX_SAFE_DROP : 1;
        for (int drop = 1; drop <= maxDrop; drop++) {
            SimPos candidate = new SimPos(nx, fy - drop, nz);
            if (!world.inBounds(candidate)) {
                return null;
            }
            if (usableCrawlNode(world, candidate, goals)) {
                return (fromStandY - world.standY(candidate)) <= MAX_SAFE_DROP + 0.5 ? candidate : null;
            }
            if (!world.isTraversableFoot(candidate)) {
                return null;
            }
        }
        return null;
    }

    private static boolean usableCrawlNode(VoxelWorldView world, SimPos pos, Map<Long, SimPos> goals) {
        return goals.containsKey(pos.asLong()) ? world.canOccupy(pos) : world.canTraverseCrawl(pos);
    }
}
