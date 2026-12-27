package dev.mcaibuilder.bridge.sim;

import dev.mcaibuilder.bridge.contracts.BuildPhase;
import dev.mcaibuilder.bridge.contracts.StepContract;
import org.junit.Test;

import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.PriorityQueue;
import java.util.Random;
import java.util.Set;
import java.util.stream.IntStream;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNotSame;
import static org.junit.Assert.assertSame;
import static org.junit.Assert.assertTrue;

public class SearchPruningAndCorridorTest {
    private static final SimBlockState STONE = SimBlockState.STONE;
    private static final SimBlockState SLAB = SimBlockState.of("minecraft:stone_slab", Map.of("type", "bottom"));
    private static final SimBlockState STAIR = SimBlockState.of("minecraft:stone_stairs",
            Map.of("half", "bottom", "facing", "east", "shape", "straight"));
    private static final SimBlockState DOOR = door("lower", false);
    private static final SimFace[] CLICK_ORDER = {
            SimFace.UP, SimFace.NORTH, SimFace.SOUTH, SimFace.WEST, SimFace.EAST, SimFace.DOWN
    };
    private static final double TOLERANCE = 1e-6;

    @Test
    public void pathParityAcrossComplex3DMultiStoryObstacleCourse() {
        InMemoryVoxelWorld world = world(-10, 17, -5, 13);
        for (int y : new int[]{0, 4, 8}) {
            floor(world, 0, 11, y, 0, 10);
            floor(world, 12, 14, y, 4, 6);
            for (int z = 1; z <= 9; z++) {
                world.setBlock(p(6, y + 1, z), z == 5 ? DOOR : STONE);
                world.setBlock(p(6, y + 2, z), z == 5 ? door("upper", false) : STONE);
            }
        }
        for (int i = 0; i <= 4; i++) {
            world.setBlock(p(1 + i, i, -1), i == 0 ? STONE : STAIR);
            world.setBlock(p(1 + i, i + 4, 11), i == 0 ? STONE : STAIR);
        }
        for (int x = 2; x <= 4; x++) {
            world.setBlock(p(x, 0, 4), SLAB);
        }
        world.setBlock(p(3, 1, 6), STONE);
        for (int drop = 1; drop <= 3; drop++) {
            int z = drop * 3 - 4;
            world.setBlock(p(-7, 3, z), STONE);
            world.setBlock(p(-6, 3 - drop, z), STONE);
        }

        List<Query> queries = new ArrayList<>(List.of(
                new Query(p(1, 1, 0), p(5, 9, 10)),
                new Query(p(5, 9, 10), p(1, 1, 0)),
                new Query(p(5, 1, 5), p(7, 1, 5)),
                new Query(p(1, 1, 4), p(3, 1, 4)),
                new Query(p(2, 1, 6), p(3, 2, 6))));
        for (int drop = 1; drop <= 3; drop++) {
            int z = drop * 3 - 4;
            queries.add(new Query(p(-7, 4, z), p(-6, 4 - drop, z)));
            queries.add(new Query(p(-6, 4 - drop, z), p(-7, 4, z)));
        }
        List<SimPos> standable = new ArrayList<>();
        for (int y = 1; y <= 9; y++) {
            for (int x = -7; x <= 14; x++) {
                for (int z = -1; z <= 11; z++) {
                    SimPos feet = p(x, y, z);
                    if (world.canStand(feet)) {
                        standable.add(feet);
                    }
                }
            }
        }
        Random random = new Random(4723);
        while (queries.size() < 100) {
            queries.add(new Query(standable.get(random.nextInt(standable.size())),
                    standable.get(random.nextInt(standable.size()))));
        }
        for (Query query : queries.subList(0, 11)) {
            referenceCost(world, query.start, Set.of(query.goal));
            VoxelPathfinder.findPath(world, query.start, query.goal);
        }

        double[] expected = new double[queries.size()];
        int reachable = 0;
        long baselineStart = System.nanoTime();
        for (int i = 0; i < queries.size(); i++) {
            Query query = queries.get(i);
            expected[i] = referenceCost(world, query.start, Set.of(query.goal));
            reachable += Double.isFinite(expected[i]) ? 1 : 0;
        }
        long baselineNanos = System.nanoTime() - baselineStart;
        for (int i : new int[]{0, 1, 2, 3, 4, 5, 7, 9}) {
            assertTrue("Expected an open route for " + queries.get(i), Double.isFinite(expected[i]));
        }
        long searchStart = System.nanoTime();
        List<VoxelPathfinder.PathResult> paths = queries.stream()
                .map(q -> VoxelPathfinder.findPath(world, q.start, q.goal)).toList();
        long searchNanos = System.nanoTime() - searchStart;
        for (int i = 0; i < queries.size(); i++) {
            Query query = queries.get(i);
            VoxelPathfinder.PathResult actual = paths.get(i);
            assertEquals(query.toString(), Double.isFinite(expected[i]), actual.reachable());
            if (actual.reachable()) {
                assertEquals(query.toString(), expected[i], verifiedCost(world, actual.waypoints(), query), TOLERANCE);
            }
            VoxelPathfinder.MultiGoalResult multi = VoxelPathfinder.findPathToAny(world, query.start,
                    List.of(query.goal, p(-8, 4, 12), query.goal), query.goal, VoxelPathfinder.MAX_STEPS);
            assertEquals(query.toString(), actual.reachable(), multi.reachable());
            if (multi.reachable()) {
                assertEquals(query.goal, multi.goal());
                assertEquals(expected[i], verifiedCost(world, multi.waypoints(), query), TOLERANCE);
            }
        }
        assertTrue("Fixture must exercise reachable and disconnected routes", reachable > 50 && reachable < 100);
        for (int i = 0; i < 9; i += 2) {
            SimPos start = queries.get(i).start;
            List<SimPos> goals = List.of(p(5, 9, 10), p(8, 5, 9), p(-6, 1, 5));
            VoxelPathfinder.MultiGoalResult multi = VoxelPathfinder.findPathToAny(world, start, goals, p(6, 4, 6), 512);
            double expectedCost = referenceCost(world, start, Set.copyOf(goals));
            assertEquals(Double.isFinite(expectedCost), multi.reachable());
            if (multi.reachable()) {
                assertEquals(expectedCost, verifiedCost(world, multi.waypoints(),
                        new Query(start, multi.goal()), Set.copyOf(goals)), TOLERANCE);
            }
        }
        System.out.printf("3D path parity: %d/100 reachable, Dijkstra %.3f ms, primitive A* %.3f ms, %.2fx%n",
                reachable, millis(baselineNanos), millis(searchNanos), (double) baselineNanos / searchNanos);
    }

    @Test
    public void flatPlateauTieBreakingPrunesTraversalProbes() {
        InMemoryVoxelWorld ground = world(-2, 50, -2, 50);
        floor(ground, -2, 50, 0, -2, 50);
        CountingWorld world = new CountingWorld(ground);
        SimPos start = p(0, 1, 0);
        SimPos goal = p(48, 1, 48);
        assertEquals(96.0, referenceCost(world, start, Set.of(goal)), TOLERANCE);
        int exhaustive = world.traversalProbes;
        world.traversalProbes = 0;
        var path = VoxelPathfinder.findPath(world, start, goal);
        assertEquals(96.0, path.distance(), TOLERANCE);
        int pruned = world.traversalProbes;
        assertTrue("Expected at least 60% fewer traversal probes", pruned < exhaustive * 0.4);
        System.out.printf("Flat plateau: %d Dijkstra traversal probes, %d primitive A* probes, %.2fx%n",
                exhaustive, pruned, (double) exhaustive / pruned);
    }

    @Test
    public void boundedSearchKeepsCostlierRoutesThatUseFewerSteps() {
        InMemoryVoxelWorld world = world(-1, 6, -1, 2);
        floor(world, 0, 4, 3, 1, 1);
        world.setBlock(p(0, 3, 0), STONE);
        for (int x = 1; x <= 4; x++) {
            world.setBlock(p(x, x - 1, 0), STONE);
        }
        world.setBlock(p(5, 3, 0), STONE);
        SimPos start = p(0, 4, 0);
        SimPos junction = p(4, 4, 0);
        SimPos goal = p(5, 4, 0);
        var unrestricted = VoxelPathfinder.findPath(world, start, goal);
        var bounded = VoxelPathfinder.findPath(world, start, goal, 5);
        assertTrue(unrestricted.reachable());
        assertEquals(7, unrestricted.steps());
        assertEquals(5, bounded.steps());
        assertEquals(p(1, 1, 0), bounded.waypoints().get(1));
        assertFalse(VoxelPathfinder.findPath(world, start, goal, 4).reachable());
        var field = VoxelPathfinder.computeLocalDistanceField(world, start, 12, 6, 4096);
        assertEquals(6, field.stepsTo(junction));
        assertEquals(5, field.stepsTo(goal));
        assertEquals(bounded.waypoints(), field.pathTo(goal));
    }

    @Test
    public void localDistanceFieldPrunesWallTrapsAndMatchesExactPaths() {
        InMemoryVoxelWorld world = world(-8, 10, -4, 10);
        floor(world, -8, 10, 0, -4, 10);
        for (int z = -4; z < 8; z++) {
            world.setBlock(p(1, 1, z), STONE);
            world.setBlock(p(1, 2, z), STONE);
        }
        SimPos start = p(0, 1, 0);
        SimPos front = p(0, 1, 3);
        SimPos behind = p(2, 1, 0);
        VoxelPathfinder.LocalDistanceField field = VoxelPathfinder.computeLocalDistanceField(world, start, 20, 64, 4096, 1);
        assertTrue(start.distSqr(behind) < start.distSqr(front));
        assertEquals(3.0, field.costTo(front), TOLERANCE);
        assertEquals(18.0, field.costTo(behind), TOLERANCE);
        assertEquals(front, List.of(behind, front).stream().min(Comparator.comparingDouble(field::costTo)).orElseThrow());
        assertEquals(start, field.origin());
        assertEquals(0, field.stepsTo(start));
        assertEquals(0.0, field.costTo(start), TOLERANCE);
        assertEquals(18, field.stepsTo(behind));
        assertEquals(18.0, verifiedCost(world, field.pathTo(behind), new Query(start, behind)), TOLERANCE);
        assertEquals(List.of(start, p(0, 1, 1), p(0, 1, 2), front), field.pathTo(front));
        assertTrue(field.reachableCount() > 150);
        assertFalse(field.isReachable(p(1, 1, 1)));
        assertEquals(Double.POSITIVE_INFINITY, field.costTo(p(1, 1, 1)), 0.0);
        assertEquals(-1, field.stepsTo(p(1, 1, 1)));
        assertTrue(field.pathTo(p(1, 1, 1)).isEmpty());
        assertSame(field, VoxelPathfinder.computeLocalDistanceField(world, start, 20, 64, 4096, 1));
        assertEquals(1, VoxelPathfinder.computeLocalDistanceField(world, start, 20, 64, 1).reachableCount());
        assertFalse(VoxelPathfinder.computeLocalDistanceField(world, start, 2).isReachable(front));
        assertFalse(VoxelPathfinder.computeLocalDistanceField(world, start, 20, 17, 4096).isReachable(behind));

        List<SimPos> goals = IntStream.rangeClosed(2, 9).boxed()
                .flatMap(x -> IntStream.rangeClosed(-3, 4).mapToObj(z -> p(x, 1, z))).toList();
        long time = System.nanoTime();
        for (SimPos goal : goals) {
            assertEquals(VoxelPathfinder.findPath(world, start, goal).distance(), field.costTo(goal), TOLERANCE);
        }
        long singleQueries = System.nanoTime() - time;
        time = System.nanoTime();
        VoxelPathfinder.LocalDistanceField recalculated = VoxelPathfinder.computeLocalDistanceField(world, start, 20);
        for (SimPos goal : goals) {
            assertEquals(field.costTo(goal), recalculated.costTo(goal), TOLERANCE);
        }
        long fieldQueries = System.nanoTime() - time;
        System.out.printf("Wall-aware ranking: %d A* queries %.3f ms, one field plus lookups %.3f ms, %.2fx%n",
                goals.size(), millis(singleQueries), millis(fieldQueries), (double) singleQueries / fieldQueries);

        world.setBlock(p(1, 1, 0), SimBlockState.AIR);
        world.setBlock(p(1, 2, 0), SimBlockState.AIR);
        VoxelPathfinder.LocalDistanceField changed = VoxelPathfinder.computeLocalDistanceField(world, start, 20, 64, 4096, 2);
        assertNotSame(field, changed);
        assertEquals(2.0, changed.costTo(behind), TOLERANCE);
        assertEquals(18.0, field.costTo(behind), TOLERANCE);
    }

    @Test
    public void sprintCorridorEnablesSprintOnSafeHallwaysAndBrakesBeforeScaffoldsAndDrops() {
        InMemoryVoxelWorld world = world(-2, 15, -2, 8);
        floor(world, -1, 14, 0, -1, 8);
        List<SimPos> hallway = IntStream.rangeClosed(0, 11).mapToObj(x -> p(x, 1, 0)).toList();
        var corridor = VoxelPathfinder.buildSprintCorridor(world, hallway);
        assertEquals(List.of(
                new VoxelPathfinder.CorridorWaypoint(hallway.get(0), false, 1.0),
                new VoxelPathfinder.CorridorWaypoint(hallway.get(9), true, 1.46),
                new VoxelPathfinder.CorridorWaypoint(hallway.get(11), false, 1.0)), corridor);
        assertEquals(List.of(), VoxelPathfinder.buildSprintCorridor(world, null));
        assertEquals(List.of(corridor.get(0)), VoxelPathfinder.buildSprintCorridor(world, List.of(hallway.get(0))));

        SimPos scaffold = hallway.get(7);
        var scaffoldCorridor = VoxelPathfinder.buildSprintCorridor(world, hallway, scaffold::equals, cell -> false);
        assertWalking(scaffoldCorridor, hallway.get(6), scaffold, hallway.get(8));
        assertTrue(scaffoldCorridor.stream().anyMatch(w -> w.sprintSafe() && w.pos().x() < 6));
        world.setBlock(hallway.get(5), door("lower", true));
        world.setBlock(hallway.get(5).above(), door("upper", true));
        assertWalking(VoxelPathfinder.buildSprintCorridor(world, hallway), hallway.get(4), hallway.get(5), hallway.get(6));
        world.setBlock(hallway.get(5), SimBlockState.AIR);
        world.setBlock(hallway.get(5).above(), SimBlockState.AIR);
        world.setBlock(hallway.get(7).below(), STAIR);
        assertWalking(VoxelPathfinder.buildSprintCorridor(world, hallway), hallway.get(6), hallway.get(7), hallway.get(8));
        world.setBlock(hallway.get(7).below(), SLAB);
        assertWalking(VoxelPathfinder.buildSprintCorridor(world, hallway), hallway.get(6), hallway.get(7), hallway.get(8));

        floor(world, -1, 14, -2, -1, 1);
        for (int x = 7; x <= 11; x++) {
            world.setBlock(p(x, 0, -1), SimBlockState.AIR);
            world.setBlock(p(x, 0, 0), STONE);
        }
        assertWalking(VoxelPathfinder.buildSprintCorridor(world, hallway), hallway.get(6), hallway.get(7),
                hallway.get(8), hallway.get(9), hallway.get(10), hallway.get(11));
        List<SimPos> drop = new ArrayList<>(hallway);
        drop.add(p(11, -1, -1));
        assertWalking(VoxelPathfinder.buildSprintCorridor(world, drop), hallway.get(11), drop.get(12));

        List<SimPos> rawTurn = List.of(p(1, 1, 2), p(2, 1, 2), p(2, 1, 3));
        assertEquals(2, VoxelPathfinder.buildSprintCorridor(world, rawTurn).size());
        world.setBlock(p(1, 2, 3), STONE);
        assertEquals("The diagonally touched corner must have headroom",
                rawTurn, VoxelPathfinder.buildSprintCorridor(world, rawTurn).stream().map(w -> w.pos()).toList());
    }

    @Test
    public void voxelReachPruningMatchesExhaustiveAndSpeedsUpBatchQueries() {
        InMemoryVoxelWorld world = world(-12, 12, -12, 12);
        floor(world, -12, 12, 0, -12, 12);
        world.setBlock(p(1, 0, 4), SLAB);
        world.setBlock(p(1, 1, 2), STONE);
        world.setBlock(p(1, 2, 2), STONE);
        world.setBlock(p(1, 3, 2), SimBlockState.of("minecraft:oak_fence"));
        world.setBlock(p(-3, 1, -3), STONE);
        world.setBlock(p(4, 0, 3), SimBlockState.of("minecraft:water"));
        world.markProtected(p(-3, 1, -3));
        List<SimBlockState> materials = List.of(STONE, STAIR, SLAB, DOOR, SimBlockState.of("minecraft:torch"),
                SimBlockState.of("minecraft:lantern", Map.of("hanging", "true")),
                SimBlockState.of("minecraft:wall_torch", Map.of("facing", "north")));
        List<AimQuery> queries = new ArrayList<>();
        Random random = new Random(749);
        for (int i = 0; i < 1000; i++) {
            int radius = i < 500 ? 4 : 10;
            SimPos target = p(random.nextInt(7) - 3, 1 + random.nextInt(4), random.nextInt(7) - 3);
            SimPos stance = target.offset(random.nextInt(2 * radius + 1) - radius, 1 - target.y(),
                    random.nextInt(2 * radius + 1) - radius);
            queries.add(new AimQuery(stance, target, materials.get(random.nextInt(materials.size())), i % 2 == 0));
        }
        int reachable = 0;
        for (AimQuery query : queries) {
            VoxelReach.AimHit expected = exhaustiveAim(world, query);
            assertEquals(query.toString(), expected, prunedAim(world, query));
            reachable += expected != null ? 1 : 0;
        }
        assertTrue("Fixture must include reachable placements", reachable >= 20);
        SimPos lanternTarget = p(1, 2, 3);
        assertTrue((VoxelReach.supportFaceMask(world, lanternTarget, false, null) & (1 << SimFace.SOUTH.ordinal())) != 0);
        assertEquals(0, VoxelReach.supportFaceMask(world, lanternTarget, true, lanternTarget.above()));
        assertEquals(0, VoxelReach.supportFaceMask(world, p(-3, 2, -3), false, null));
        assertEquals(0, VoxelReach.supportFaceMask(world, p(4, 1, 3), false, null));

        runAimBatch(world, queries, 10, false);
        runAimBatch(world, queries, 10, true);
        long baseline = runAimBatch(world, queries, 40, false);
        long pruned = runAimBatch(world, queries, 40, true);
        double throughput = 40_000 * 1e9 / pruned;
        System.out.printf("Reach pruning: %d/1000 placed, exhaustive %.3f ms, pruned %.3f ms, %.2fx, %.0f queries/s%n",
                reachable, millis(baseline), millis(pruned), (double) baseline / pruned, throughput);
        assertTrue("Expected more than 50,000 stance queries/s, got " + throughput, throughput > 50_000);
    }

    @Test
    public void clusterTourUsesNearbySupportedTargetsWithinEachHeight() {
        List<PhaseClusterScheduler.SimTarget> input = new ArrayList<>();
        var contract = new StepContract(BuildPhase.STRUCTURE, "tour", false);
        for (int y = 0; y < 2; y++) {
            for (int z = 0; z < 3; z++) {
                for (int x = 0; x < 5; x++) {
                    SimPos pos = p(x, y, z);
                    input.add(new PhaseClusterScheduler.SimTarget(input.size(), pos, pos, STONE, contract, true));
                }
            }
        }
        var tour = PhaseClusterScheduler.schedule(input, Set.of(), List.of(), pos -> pos.y() == 0);
        assertEquals(tour, PhaseClusterScheduler.schedule(input, Set.of(), List.of(), pos -> pos.y() == 0));
        assertEquals(30, tour.size());
        assertTrue(tour.subList(0, 15).stream().allMatch(target -> target.world().y() == 0));
        assertEquals(p(0, 0, 0), tour.get(0).world());
        assertEquals(p(1, 0, 0), tour.get(1).world());
        assertEquals(tour.get(14).world().above(), tour.get(15).world());
        assertTrue(tourDistance(tour) < tourDistance(PhaseClusterScheduler.legacyOrder(input)));
    }

    private static double tourDistance(List<PhaseClusterScheduler.ScheduledTarget> order) {
        double distance = 0.0;
        for (int i = 1; i < order.size(); i++) {
            distance += Math.sqrt(order.get(i - 1).world().distSqr(order.get(i).world()));
        }
        return distance;
    }

    private record Query(SimPos start, SimPos goal) {}

    private record CostNode(SimPos pos, double cost) {}

    private record AimQuery(SimPos stance, SimPos target, SimBlockState desired, boolean replica) {}

    private static final class CountingWorld implements VoxelWorldView {
        private final InMemoryVoxelWorld world;
        private int traversalProbes;

        CountingWorld(InMemoryVoxelWorld world) {
            this.world = world;
        }

        @Override public boolean inBounds(SimPos pos) { return world.inBounds(pos); }
        @Override public boolean canTravelAt(SimPos pos) { return world.canTravelAt(pos); }
        @Override public boolean canBuildAt(SimPos pos) { return world.canBuildAt(pos); }
        @Override public SimBlockState getBlock(SimPos pos) { return world.getBlock(pos); }
        @Override public boolean isProtectedFacility(SimPos pos) { return world.isProtectedFacility(pos); }

        @Override
        public boolean canTraverse(SimPos pos) {
            traversalProbes++;
            return world.canTraverse(pos);
        }
    }

    private static double referenceCost(VoxelWorldView world, SimPos start, Set<SimPos> goals) {
        PriorityQueue<CostNode> queue = new PriorityQueue<>(Comparator.comparingDouble(CostNode::cost));
        Map<SimPos, Double> best = new HashMap<>();
        best.put(start, 0.0);
        queue.add(new CostNode(start, 0.0));
        while (!queue.isEmpty()) {
            CostNode node = queue.remove();
            if (node.cost > best.get(node.pos) + TOLERANCE) {
                continue;
            }
            if (goals.contains(node.pos) && world.canStand(node.pos)) {
                return node.cost;
            }
            for (SimFace dir : SimFace.HORIZONTAL) {
                SimPos next = referenceStep(world, node.pos, dir, goals);
                if (next != null) {
                    double cost = node.cost + stepCost(world, node.pos, next, dir);
                    if (cost + TOLERANCE < best.getOrDefault(next, Double.POSITIVE_INFINITY)) {
                        best.put(next, cost);
                        queue.add(new CostNode(next, cost));
                    }
                }
            }
        }
        return Double.POSITIVE_INFINITY;
    }

    private static SimPos referenceStep(VoxelWorldView world, SimPos from, SimFace dir, Set<SimPos> goals) {
        SimPos flat = from.relative(dir);
        double y = world.standY(from);
        boolean jumpHeadroom = world.isPassable(from.above(2));
        if (usable(world, flat, goals)) {
            double rise = world.standY(flat) - y;
            if (Math.abs(rise) <= 1.001 && (rise <= 0.501 || jumpHeadroom)) {
                return flat;
            }
        }
        SimPos up = flat.above();
        if (usable(world, up, goals)) {
            double rise = world.standY(up) - y;
            if (rise >= -0.5 && rise <= 1.001 && (jumpHeadroom
                    || world.getBlock(flat).hasStepTreadForStep(dir.stepX(), dir.stepZ()))) {
                return up;
            }
        }
        if (!world.isTraversableFoot(flat)) {
            return null;
        }
        int dropLimit = world.isTraversableFoot(up) ? 3
                : world.getBlock(from.below()).hasStepTreadForStep(-dir.stepX(), -dir.stepZ()) ? 1 : 0;
        for (int drop = 1; drop <= dropLimit; drop++) {
            SimPos down = flat.below(drop);
            if (!world.inBounds(down)) {
                break;
            }
            if (usable(world, down, goals)) {
                return y - world.standY(down) <= 3.5 ? down : null;
            }
            if (!world.isTraversableFoot(down)) {
                break;
            }
        }
        return null;
    }

    private static boolean usable(VoxelWorldView world, SimPos pos, Set<SimPos> goals) {
        return goals.contains(pos) ? world.canStand(pos) : world.canTraverse(pos);
    }

    private static double stepCost(VoxelWorldView world, SimPos from, SimPos to, SimFace dir) {
        double rise = world.standY(to) - world.standY(from);
        double penalty = rise < -1.1 ? (-rise - 1.0) * 1.35 : 0.0;
        if (rise > 0.6 && !world.getBlock(to.below()).hasStepTreadForStep(dir.stepX(), dir.stepZ())) {
            penalty = 0.2;
        }
        return Math.sqrt(1.0 + rise * rise) + penalty;
    }

    private static double verifiedCost(VoxelWorldView world, List<SimPos> path, Query query) {
        return verifiedCost(world, path, query, Set.of(query.goal));
    }

    private static double verifiedCost(VoxelWorldView world, List<SimPos> path, Query query, Set<SimPos> goals) {
        assertEquals(query.start, path.get(0));
        assertEquals(query.goal, path.get(path.size() - 1));
        double cost = 0.0;
        for (int i = 1; i < path.size(); i++) {
            SimPos from = path.get(i - 1);
            SimPos to = path.get(i);
            SimFace direction = SimFace.HORIZONTAL.stream()
                    .filter(d -> to.x() - from.x() == d.stepX() && to.z() - from.z() == d.stepZ())
                    .findFirst().orElseThrow();
            assertEquals(to, referenceStep(world, from, direction, goals));
            cost += stepCost(world, from, to, direction);
        }
        return cost;
    }

    private static VoxelReach.AimHit exhaustiveAim(VoxelWorldView world, AimQuery query) {
        SimPos stance = query.stance;
        SimPos target = query.target;
        SimBlockState desired = query.desired;
        if (!world.canStand(stance) || VoxelReach.intersectsActorAt(world, stance, target)
                || (desired.isPairedLower() && VoxelReach.intersectsActorAt(world, stance, target.above()))
                || !VoxelReach.canSurviveAt(world, target, desired)
                || VoxelReach.wouldEntombStance(world, stance, target, desired)) {
            return null;
        }
        SimVec3 eye = world.standPoint(stance).add(0, VoxelReach.EYE_HEIGHT, 0);
        double dx = eye.x() - (target.x() + 0.5);
        double dy = eye.y() - (target.y() + 0.5);
        double dz = eye.z() - (target.z() + 0.5);
        if (dx * dx + dy * dy + dz * dz > 38.0) {
            return null;
        }
        SimPos anchor = desired.isLight() ? VoxelReach.requiredLightAttachment(target, desired)
                : desired.isPairedLower() ? target.below() : null;
        for (SimFace face : CLICK_ORDER) {
            SimPos clicked = target.relative(face.opposite());
            if ((anchor != null && !anchor.equals(clicked))
                    || !world.inBounds(clicked) || world.isProtectedFacility(clicked)) {
                continue;
            }
            SimBlockState support = world.getBlock(clicked);
            if (support.canClickForSupport()
                    && (!desired.isLight() || support.canSupportCenter(face) || support.isFaceSturdy(face))) {
                VoxelReach.AimHit hit = VoxelReach.tracePlacementFace(world, target, desired, query.replica,
                        stance, eye, clicked, support, face);
                if (hit != null) {
                    return hit;
                }
            }
        }
        return null;
    }

    private static VoxelReach.AimHit prunedAim(VoxelWorldView world, AimQuery query) {
        return VoxelReach.choosePlacementAim(world, query.target, query.desired, query.replica, query.stance);
    }

    private static long runAimBatch(VoxelWorldView world, List<AimQuery> queries, int rounds, boolean pruned) {
        int hits = 0;
        long started = System.nanoTime();
        for (int round = 0; round < rounds; round++) {
            for (AimQuery query : queries) {
                VoxelReach.AimHit hit = pruned ? prunedAim(world, query) : exhaustiveAim(world, query);
                hits += hit == null ? 0 : 1;
            }
        }
        assertTrue(hits > 0);
        return System.nanoTime() - started;
    }

    private static void assertWalking(List<VoxelPathfinder.CorridorWaypoint> corridor, SimPos... positions) {
        for (SimPos pos : positions) {
            assertTrue("Expected precision waypoint at " + pos + " in " + corridor,
                    corridor.contains(new VoxelPathfinder.CorridorWaypoint(pos, false, 1.0)));
        }
    }

    private static double millis(long nanos) {
        return nanos / 1_000_000.0;
    }

    private static InMemoryVoxelWorld world(int minX, int maxX, int minZ, int maxZ) {
        return new InMemoryVoxelWorld(p(minX, -4, minZ), p(maxX, 14, maxZ), SimPos.ZERO, SimPos.ZERO, SimPos.ZERO);
    }

    private static void floor(InMemoryVoxelWorld world, int minX, int maxX, int y, int minZ, int maxZ) {
        for (int z = minZ; z <= maxZ; z++) {
            for (int x = minX; x <= maxX; x++) {
                world.setBlock(p(x, y, z), STONE);
            }
        }
    }

    private static SimPos p(int x, int y, int z) {
        return new SimPos(x, y, z);
    }

    private static SimBlockState door(String half, boolean open) {
        return SimBlockState.of("minecraft:oak_door",
                Map.of("half", half, "open", Boolean.toString(open), "facing", "east", "hinge", "left"));
    }
}
